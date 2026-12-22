"""Prefix-based source approvals, evaluated against current IPAM state.

Only selected source addresses and overlapping protected prefixes in their
own IPAM namespace and address family participate. A supernet selection
must not bypass protection on a more specific prefix.
"""
from ipaddress import ip_address, ip_network

from django.core.exceptions import ValidationError
from django.db.models import Q
from nautobot.ipam.models import Prefix
from nautobot_firewall_models.models import AddressObject

REQUIRED = "source_approval_required"
GROUP = "source_approval_group"
SOURCE_KEY = "source:"


def protected_prefixes():
    """Only explicitly protected prefixes participate; absent fields are opt-in."""
    return Prefix.objects.filter(**{f"_custom_field_data__{REQUIRED}": True})


def source_bounds(obj):
    """Use a host IP, not its interface mask; an AddressObject prefix is a range."""
    if obj.ip_address_id:
        address = obj.ip_address
        host = ip_address(str(address.host))
        return address.parent.namespace_id, host.version, str(host), str(host)
    prefix = obj.prefix
    network = ip_network(str(prefix.prefix), strict=False)
    return prefix.namespace_id, network.version, str(network.network_address), str(network.broadcast_address)


def matching_prefixes(obj):
    namespace, version, first, last = source_bounds(obj)
    return protected_prefixes().filter(
        namespace_id=namespace, ip_version=version, network__lte=last, broadcast__gte=first
    ).order_by("pk")


def add_source_approvers(result, source_objects, group_model):
    """Add independent scopes by group, retaining a deterministic audit trail."""
    requirements = {}
    groups_by_name = {}

    for obj, row in source_objects:
        for prefix in matching_prefixes(obj):
            name = prefix.cf.get(GROUP)
            if not isinstance(name, str) or not name.strip() or name != name.strip():
                raise ValidationError(f"{prefix.prefix}: skyddat källprefix saknar godkännargrupp.")
            if name not in groups_by_name:
                # The exact name check also guards against a case-insensitive
                # database collation silently resolving the wrong group.
                group = group_model.objects.filter(name=name).first()
                if group is None or group.name != name:
                    raise ValidationError(f"{prefix.prefix}: källgodkännargruppen finns inte: {name}.")
                groups_by_name[name] = group
            group = groups_by_name[name]
            key = SOURCE_KEY + group.name
            if key in result["approvers"] and key not in requirements:
                raise ValidationError(f"Källgodkännandet kolliderar med ett annat godkännandeansvar: {key}.")
            result["approvers"][key] = str(group.pk)
            scope = requirements.setdefault(key, {"group_name": group.name, "matches": []})
            scope["matches"].append({
                "prefix_id": str(prefix.pk),
                "prefix": str(prefix.prefix),
                "namespace_id": str(prefix.namespace_id),
                "source": row,
            })

    # External groups have no known membership and cannot be matched safely.
    # Preserve the old lab behavior until a source policy is activated.
    if any(row.get("kind") == "external_group" for row in result["source"]):
        if protected_prefixes().filter(namespace__name="Firewall-Lab").exists():
            raise ValidationError("Extern källgrupp saknar medlemskap för kontroll av skyddade källprefix.")

    if requirements:
        for scope in requirements.values():
            scope["matches"].sort(
                key=lambda match: (match["prefix_id"], match["source"]["group"], match["source"]["id"])
            )
        # Omit the field for rules that have no source approval: old approved
        # snapshots remain byte-for-byte compatible when no requirement applies.
        result["source_requirements"] = {key: requirements[key] for key in sorted(requirements)}


def source_visibility(group_names):
    """Return candidate rules for the GUI without bypassing Object Permissions.

    Final group authorization uses the recomputed snapshot in context_for()
    or locked_context(). This query only selects possible queue entries.
    """
    prefixes = protected_prefixes().filter(
        **{f"_custom_field_data__{GROUP}__in": list(group_names)}
    ).filter(namespace__name="Firewall-Lab")

    address_filter = Q(pk__in=[])
    for prefix in prefixes.iterator():
        if prefix.cf.get(GROUP) not in group_names:
            continue
        first, last = str(prefix.network), str(prefix.broadcast)
        address_filter |= Q(
            prefix__namespace_id=prefix.namespace_id,
            prefix__ip_version=prefix.ip_version,
            prefix__network__lte=last,
            prefix__broadcast__gte=first,
        ) | Q(
            ip_address__parent__namespace_id=prefix.namespace_id,
            ip_address__ip_version=prefix.ip_version,
            ip_address__host__gte=first,
            ip_address__host__lte=last,
        )

    addresses = AddressObject.objects.filter(address_filter).values("pk")
    return Q(source_addresses__in=addresses) | Q(source_address_groups__address_objects__in=addresses)
