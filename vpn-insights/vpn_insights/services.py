"""Read-only projections; avoid leaking labels derived from hidden relations."""
from collections import defaultdict
from uuid import UUID

from django.db.models import Count, Q
from django.urls import reverse
from django.utils.http import urlencode
from nautobot.dcim.models import Device, Interface
from nautobot.extras.models import Role, DynamicGroup
from nautobot.ipam.models import IPAddress, Prefix
from nautobot.tenancy.models import Tenant
from nautobot.vpn.models import VPN, VPNProfile, VPNPhase1Policy, VPNPhase2Policy, VPNTunnel, VPNTunnelEndpoint

PAGE_SIZE = 24
FILTER_KEYS = ("q", "status", "vpn", "tenant", "encapsulation")
STATUS_GROUPS = {
    "up": {"active", "up", "established", "vpn-lab up"},
    "down": {"down", "failed", "vpn-lab down"},
    "maintenance": {"maintenance", "planned", "vpn-lab maintenance"},
}
BADGES = {"up": "green", "down": "red", "maintenance": "amber", "other": "neutral"}


def visible(model, user):
    return model.objects.restrict(user, "view")


def ids(qs, field="pk"):
    return qs.order_by().values(field)


def uuid_or_none(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


def related(model, user, keys):
    keys = {key for key in keys if key}
    return visible(model, user).filter(pk__in=keys).in_bulk() if keys else {}


def link(obj, label=None):
    return {"label": str(label if label is not None else obj), "url": obj.get_absolute_url()} if obj else None


def category(status):
    key = (status or "").casefold()
    return next((kind for kind, names in STATUS_GROUPS.items() if key in names), "other")


def status_names(qs):
    return qs.order_by().values_list("status__name", flat=True).distinct()


def filter_tunnels(user, params):
    qs = visible(VPNTunnel, user)
    values = {key: (params.get(key) or "").strip()[:120] for key in FILTER_KEYS}
    if values["status"] in (*STATUS_GROUPS, "other"):
        # Resolve real spellings in Python, avoiding MySQL case-sensitive LIKE.
        names = [name for name in status_names(qs) if category(name) == values["status"]]
        qs = qs.filter(status__name__in=names)
    elif values["status"]:
        values["status"] = ""
    if values["encapsulation"]:
        if values["encapsulation"] in dict(VPNTunnel._meta.get_field("encapsulation").flatchoices):
            qs = qs.filter(encapsulation=values["encapsulation"])
        else:
            values["encapsulation"] = ""
    for key, model, field in (("vpn", VPN, "vpn_id"), ("tenant", Tenant, "tenant_id")):
        if values[key]:
            pk = uuid_or_none(values[key])
            qs = qs.filter(**{field: pk, field + "__in": ids(visible(model, user))}) if pk else qs.none()
    if values["q"]:
        query = values["q"]
        devices = visible(Device, user).filter(name__icontains=query)
        addresses = visible(IPAddress, user)
        # Match exact host when entered as an address (avoid binary-host contains).
        from ipaddress import ip_address
        try:
            addresses = addresses.filter(host=str(ip_address(query)))
        except ValueError:
            addresses = addresses.none()
        endpoints = visible(VPNTunnelEndpoint, user).filter(
            Q(source_fqdn__icontains=query) | Q(device_id__in=ids(devices)) |
            Q(source_ipaddress_id__in=ids(addresses)))
        vpns = visible(VPN, user).filter(name__icontains=query)
        qs = qs.filter(Q(name__icontains=query) | Q(tunnel_id__icontains=query) |
                       Q(endpoint_a_id__in=ids(endpoints)) | Q(endpoint_z_id__in=ids(endpoints)) |
                       Q(vpn_id__in=ids(vpns)))
    return qs.select_related("status").order_by("name", "pk"), values


def options(user):
    base = visible(VPNTunnel, user)
    encapsulations = set(base.order_by().values_list("encapsulation", flat=True).distinct())
    return {
        "vpns": visible(VPN, user).filter(pk__in=ids(base, "vpn_id")).order_by("name"),
        "tenants": visible(Tenant, user).filter(pk__in=ids(base, "tenant_id")).order_by("name"),
        "encapsulations": [(key, label) for key, label in VPNTunnel._meta.get_field("encapsulation").flatchoices
                           if key and key in encapsulations],
    }


def summary(user, qs):
    result = {"total": 0, "up": 0, "down": 0, "maintenance": 0, "other": 0}
    for row in qs.order_by().values("status__name").annotate(n=Count("pk", distinct=True)):
        result[category(row["status__name"])] += row["n"]
        result["total"] += row["n"]
    result["endpoints"] = visible(VPNTunnelEndpoint, user).filter(
        Q(pk__in=ids(qs, "endpoint_a_id")) | Q(pk__in=ids(qs, "endpoint_z_id"))).count()
    result["vpns"] = visible(VPN, user).filter(pk__in=ids(qs, "vpn_id")).count()
    for kind in (*STATUS_GROUPS, "other"):
        result[kind + "_pct"] = round(100 * result[kind] / result["total"]) if result["total"] else 0
    return result


def url(filters, page=1, selected=None):
    params = {key: value for key, value in filters.items() if value}
    params["page"] = page
    if selected:
        params["tunnel"] = str(selected)
    return reverse("plugins:vpn_insights:dashboard") + "?" + urlencode(params) + ("#vpn-selected" if selected else "")


def endpoints(user, tunnel_list):
    objects = related(VPNTunnelEndpoint, user, [key for t in tunnel_list for key in (t.endpoint_a_id, t.endpoint_z_id)])
    devices = related(Device, user, [e.device_id for e in objects.values()])
    ips = related(IPAddress, user, [e.source_ipaddress_id for e in objects.values()])
    interfaces = related(Interface, user, [key for e in objects.values() for key in (e.source_interface_id, e.tunnel_interface_id)])
    roles = related(Role, user, [e.role_id for e in objects.values()])
    result = {}
    for key, e in objects.items():
        device = devices.get(e.device_id)
        ip = ips.get(e.source_ipaddress_id)
        source = interfaces.get(e.source_interface_id)
        # Never use endpoint.name (which may include an invisible device or IP).
        label = device.name if device else e.source_fqdn or (str(ip.host) if ip else "Endpoint")
        result[key] = {"id": key, **link(e, label), "fqdn": e.source_fqdn,
                       "ip": link(ip, str(ip.host)) if ip else None,
                       "device": link(device, device.name) if device else None,
                       "source_interface": link(source, source.name) if source else None,
                       "tunnel_interface": link(interfaces[e.tunnel_interface_id], interfaces[e.tunnel_interface_id].name)
                           if e.tunnel_interface_id in interfaces else None,
                       "role": link(roles.get(e.role_id)), "profile_id": e.vpn_profile_id}
    return result


def tunnel_rows(user, tunnels, filters, page, chosen):
    ep = endpoints(user, tunnels)
    vpns = related(VPN, user, [t.vpn_id for t in tunnels])
    tenants = related(Tenant, user, [t.tenant_id for t in tunnels])
    rows = []
    for t in tunnels:
        state = category(t.status.name)
        rows.append({"id": t.pk, "name": t.name, "native": t.get_absolute_url(), "url": url(filters, page, t.pk),
                     "selected": t.pk == chosen, "a": ep.get(t.endpoint_a_id), "z": ep.get(t.endpoint_z_id),
                     "status": t.status.name, "state": state, "badge": BADGES[state],
                     "vpn": link(vpns.get(t.vpn_id)), "tenant": link(tenants.get(t.tenant_id)),
                     "encapsulation": t.get_encapsulation_display() or "Unspecified"})
    return rows


def topology(rows):
    # Group only by visible endpoint IDs. Hidden endpoints are never correlated.
    groups = {}
    for row in rows:
        key = row["a"]["id"] if row["a"] else row["id"]
        group = groups.setdefault(key, {"a": row["a"], "links": []})
        group["links"].append(row)
    return list(groups.values())


def profile_data(user, profile):
    if not profile:
        return None
    phases = []
    for model, relation, fields in (
        (VPNPhase1Policy, "vpn_phase1_policies", ("ike_version", "authentication_method", "encryption_algorithm",
                                               "integrity_algorithm", "dh_group", "lifetime_seconds")),
        (VPNPhase2Policy, "vpn_phase2_policies", ("encryption_algorithm", "integrity_algorithm", "pfs_group", "lifetime")),
    ):
        policies = visible(model, user).filter(vpn_profiles=profile).order_by("name")[:30]
        phases.append([{**link(p), "settings": [(p._meta.get_field(field).verbose_name,
                                               ", ".join(str(x) for x in getattr(p, field)) if isinstance(getattr(p, field), list)
                                               else getattr(p, field)) for field in fields]} for p in policies])
    return {**link(profile), "keepalive": profile.keepalive_enabled,
            "interval": profile.keepalive_interval, "retries": profile.keepalive_retries,
            "nat": profile.nat_traversal, "phase1": phases[0], "phase2": phases[1]}


def detail(user, tunnel):
    row = tunnel_rows(user, [tunnel], {}, 1, tunnel.pk)[0]
    vpn = related(VPN, user, [tunnel.vpn_id]).get(tunnel.vpn_id)
    for side in ("a", "z"):
        endpoint = row[side]
        if endpoint:
            endpoint["prefixes"] = [link(p, p.prefix) for p in visible(Prefix, user).filter(
                vpn_tunnel_endpoints=endpoint["id"]).order_by("network", "prefix_length")[:50]]
            endpoint["dynamic_groups"] = [link(g) for g in visible(DynamicGroup, user).filter(
                vpn_tunnel_endpoints=endpoint["id"]).order_by("name")[:30]]
    sources = [("Tunnel", tunnel.vpn_profile_id), ("VPN (configured separately)", vpn.vpn_profile_id if vpn else None)]
    sources += [("Endpoint " + side.upper(), row[side]["profile_id"]) for side in ("a", "z") if row[side]]
    profiles = related(VPNProfile, user, [key for _, key in sources])
    grouped = defaultdict(list)
    for label, key in sources:
        if key in profiles:
            grouped[key].append(label)
    row["profiles"] = [{"sources": ", ".join(labels), **profile_data(user, profiles[key])} for key, labels in grouped.items()]
    row.update({"tunnel_id": tunnel.tunnel_id, "description": tunnel.description,
                "updated": tunnel.last_updated, "visual": reverse("plugins:vpn_insights:visual", kwargs={"pk": tunnel.pk})})
    return row
