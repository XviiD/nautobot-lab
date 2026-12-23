"""Read-only, object-permission-aware projections of native Nautobot models.

Never return unfiltered related objects to templates. All counts and links
are derived from each model's restricted queryset; inaccessible relations
are intentionally indistinguishable from unavailable relations.
"""
from collections import defaultdict
from django.apps import apps
from datetime import timedelta
from ipaddress import ip_address
from uuid import UUID

from django.db.models import Count, F, Q
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from nautobot.cloud.models import CloudService
from nautobot.dcim.models import Device, DeviceRedundancyGroup, VirtualChassis
from nautobot.ipam.models import IPAddress, Prefix
from nautobot.load_balancers.models import (
    CertificateProfile, HealthCheckMonitor, LoadBalancerPool, LoadBalancerPoolMember,
    LoadBalancerPoolMemberCertificateProfileAssignment, VirtualServer,
)
from nautobot.tenancy.models import Tenant

PAGE_SIZE = 25
MEMBER_LIMIT = 200
CERT_LIMIT = 100
SHARED_LIMIT = 30
FILTER_KEYS = ("q", "enabled", "protocol", "tenant", "ha_group", "certificate")


def visible(model, user):
    return model.objects.restrict(user, "view")


def _ids(qs, field="pk"):
    # Remove default ordering from subqueries for consistent cross-DB SQL.
    return qs.order_by().values(field)


def uuid_or_none(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


def _related(model, user, ids):
    ids = {pk for pk in ids if pk}
    return visible(model, user).filter(pk__in=ids).in_bulk() if ids else {}


def _link(obj, *, label=None):
    if obj is None:
        return None
    return {"label": str(label if label is not None else obj), "url": obj.get_absolute_url()}


def _listener(ip, port):
    if ip is None:
        return "Unavailable"
    host = str(ip.host)
    if port is None:
        return host
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _search_ip_and_port(query):
    candidate, port = query, None
    if query.startswith("[") and "]:" in query:
        candidate, raw_port = query[1:].split("]:", 1)
        if not raw_port.isdigit() or not 0 <= int(raw_port) <= 65535:
            return None, None
        port = int(raw_port)
    elif query.count(":") == 1 and "." in query:
        candidate, raw_port = query.rsplit(":", 1)
        if not raw_port.isdigit() or not 0 <= int(raw_port) <= 65535:
            return None, None
        port = int(raw_port)
    try:
        return str(ip_address(candidate)), port
    except ValueError:
        return None, None


def _member_qs(user, pools):
    return visible(LoadBalancerPoolMember, user).filter(load_balancer_pool_id__in=_ids(pools))


def _pools_for(user, servers):
    return visible(LoadBalancerPool, user).filter(pk__in=_ids(servers, "load_balancer_pool_id"))


def _certs_for(user, servers, members):
    return visible(CertificateProfile, user).filter(
        Q(virtual_servers__in=_ids(servers)) | Q(load_balancer_pool_members__in=_ids(members))
    ).distinct()


def filter_servers(user, params):
    """Filter only against names/IDs from independently visible relations."""
    qs = visible(VirtualServer, user)
    values = {key: (params.get(key) or "").strip()[:255] for key in FILTER_KEYS}
    values["q"] = values["q"][:120]

    if values["enabled"] in ("enabled", "disabled"):
        qs = qs.filter(enabled=values["enabled"] == "enabled")
    elif values["enabled"]:
        values["enabled"] = ""

    protocol_choices = dict(VirtualServer._meta.get_field("protocol").flatchoices)
    if values["protocol"] in protocol_choices and values["protocol"]:
        qs = qs.filter(protocol=values["protocol"])
    elif values["protocol"]:
        values["protocol"] = ""

    # Never allow filtering by a related object's ID if that object is hidden.
    for key, model, field in (
        ("tenant", Tenant, "tenant_id"),
        ("ha_group", DeviceRedundancyGroup, "device_redundancy_group_id"),
    ):
        if values[key]:
            pk = uuid_or_none(values[key])
            if pk is None:
                qs = qs.none()
            else:
                qs = qs.filter(**{field: pk}).filter(
                    **{f"{field}__in": _ids(visible(model, user).filter(pk=pk))}
                )

    query = values["q"]
    if query:
        pools = visible(LoadBalancerPool, user).filter(name__icontains=query)
        ips = visible(IPAddress, user)
        term = Q(name__icontains=query) | Q(load_balancer_pool_id__in=_ids(pools)) | Q(
            vip_id__in=_ids(ips.filter(dns_name__icontains=query))
        )
        host, port = _search_ip_and_port(query)
        if host is not None:
            ip_term = Q(vip_id__in=_ids(ips.filter(host=host)))
            if port is not None:
                ip_term &= Q(port=port)
            term |= ip_term
        qs = qs.filter(term)

    if values["certificate"] in ("due", "expired"):
        now = timezone.now()
        cutoff = now if values["certificate"] == "expired" else now + timedelta(days=30)
        due = visible(CertificateProfile, user).filter(expiration_date__lte=cutoff)
        due_members = visible(LoadBalancerPoolMember, user).filter(certificate_profiles__in=_ids(due))
        due_pools = visible(LoadBalancerPool, user).filter(pk__in=_ids(due_members, "load_balancer_pool_id"))
        qs = qs.filter(Q(certificate_profiles__in=_ids(due)) | Q(load_balancer_pool_id__in=_ids(due_pools))).distinct()
    elif values["certificate"]:
        values["certificate"] = ""

    return qs.order_by("name", "pk"), values


def filter_options(user):
    base = visible(VirtualServer, user)
    tenants = visible(Tenant, user).filter(pk__in=_ids(base, "tenant_id")).order_by("name", "pk")
    groups = visible(DeviceRedundancyGroup, user).filter(
        pk__in=_ids(base, "device_redundancy_group_id")
    ).order_by("name", "pk")
    protocols = dict(VirtualServer._meta.get_field("protocol").flatchoices)
    available = base.order_by().values_list("protocol", flat=True).distinct()
    return {
        "tenants": tenants,
        "groups": groups,
        "protocols": [(key, protocols.get(key, key)) for key in sorted(available) if key],
    }


def _status_summary(members):
    summary = members.annotate(status_normalized=Lower("status__name")).aggregate(
        total=Count("pk"), active=Count("pk", filter=Q(status_normalized="active")),
        maintenance=Count("pk", filter=Q(status_normalized="maintenance")),
        failed=Count("pk", filter=Q(status_normalized="failed")),
    )
    summary["other"] = summary["total"] - summary["active"] - summary["maintenance"] - summary["failed"]
    for key in ("active", "maintenance", "failed", "other"):
        summary[f"{key}_pct"] = round(100 * summary[key] / summary["total"]) if summary["total"] else 0
    return summary


def fleet_summary(user, servers):
    pools = _pools_for(user, servers)
    members = _member_qs(user, pools)
    certs = _certs_for(user, servers, members)
    now = timezone.now()
    # Avoid COUNT(DISTINCT expiry) etc. across M2M joins: use distinct IDs.
    certs = visible(CertificateProfile, user).filter(pk__in=_ids(certs))
    number = servers.aggregate(total=Count("pk", distinct=True), enabled=Count("pk", filter=Q(enabled=True), distinct=True))
    return {
        "servers": number["total"], "enabled": number["enabled"], "disabled": number["total"] - number["enabled"],
        "pools": pools.count(), "members": _status_summary(members),
        "certificates": certs.count(),
        "cert_expired": certs.filter(expiration_date__lte=now).count(),
        "cert_due": certs.filter(expiration_date__gt=now, expiration_date__lte=now + timedelta(days=30)).count(),
        "cert_unknown": certs.filter(expiration_date__isnull=True).count(),
    }


def url_with_params(values, *, page=None, selected=None, anchor=""):
    params = {key: values[key] for key in FILTER_KEYS if values.get(key)}
    if page is not None:
        params["page"] = page
    if selected:
        params["vs"] = str(selected)
    url = reverse("plugins:lb_insights:dashboard")
    return url + (f"?{urlencode(params)}" if params else "") + anchor


def server_rows(user, servers, values, page_number, selected):
    servers = list(servers)
    ips = _related(IPAddress, user, [s.vip_id for s in servers])
    pools = _related(LoadBalancerPool, user, [s.load_balancer_pool_id for s in servers])
    tenants = _related(Tenant, user, [s.tenant_id for s in servers])
    groups = _related(DeviceRedundancyGroup, user, [s.device_redundancy_group_id for s in servers])
    stats = {
        row["load_balancer_pool_id"]: row for row in visible(LoadBalancerPoolMember, user)
        .filter(load_balancer_pool_id__in=pools.keys()).annotate(status_normalized=Lower("status__name")).order_by().values("load_balancer_pool_id")
        .annotate(total=Count("pk"), active=Count("pk", filter=Q(status_normalized="active")))
    }
    return [{
        "id": s.pk, "name": s.name, "selected": s.pk == selected,
        "url": url_with_params(values, page=page_number, selected=s.pk, anchor="#lb-selected"),
        "native_url": s.get_absolute_url(),
        "listener": _listener(ips.get(s.vip_id), s.port),
        "protocol": s.get_protocol_display() or "—", "layer": s.get_load_balancer_type_display() or "—",
        "enabled": s.enabled,
        "tenant": _link(tenants.get(s.tenant_id)), "group": _link(groups.get(s.device_redundancy_group_id)),
        "pool": _link(pools.get(s.load_balancer_pool_id)),
        "member_summary": stats.get(s.load_balancer_pool_id, {"total": 0, "active": 0})
                           if s.load_balancer_pool_id in pools else None,
    } for s in servers]


def _monitor(monitor):
    if monitor is None:
        return None
    return {
        **_link(monitor), "type": monitor.get_health_check_type_display() or "—",
        "port": monitor.port, "interval": monitor.interval, "retry": monitor.retry, "timeout": monitor.timeout,
    }


def _cert(cert, now, direct=False, backend=False):
    expires = cert.expiration_date
    days = (timezone.localtime(expires).date() - timezone.localtime(now).date()).days if expires else None
    if expires is None:
        badge, text = "neutral", "No expiry recorded"
    elif expires <= now:
        badge, text = "red", "Expired"
    elif expires <= now + timedelta(days=30):
        badge, text = "amber", "Expires within 30 days"
    else:
        badge, text = "green", "Not due within 30 days"
    return {
        **_link(cert), "type": cert.get_certificate_type_display() or "Unspecified",
        "expires": expires, "days": days, "badge": badge, "expiry_label": text,
        "direct": direct, "backend": backend, "cipher": cert.cipher,
    }


def server_detail(user, server):
    """Project a restricted virtual server plus separately restricted relations."""
    vip = _related(IPAddress, user, [server.vip_id]).get(server.vip_id)
    pool = _related(LoadBalancerPool, user, [server.load_balancer_pool_id]).get(server.load_balancer_pool_id)
    prefix = _related(Prefix, user, [server.source_nat_pool_id]).get(server.source_nat_pool_id)
    tenant = _related(Tenant, user, [server.tenant_id]).get(server.tenant_id)
    group = _related(DeviceRedundancyGroup, user, [server.device_redundancy_group_id]).get(server.device_redundancy_group_id)
    devices = _related(Device, user, [server.device_id])
    cloud = _related(CloudService, user, [server.cloud_service_id])
    chassis = _related(VirtualChassis, user, [server.virtual_chassis_id])
    assignments = []
    for kind, obj in (
        ("HA group", group), ("Device", devices.get(server.device_id)),
        ("Cloud service", cloud.get(server.cloud_service_id)), ("Virtual chassis", chassis.get(server.virtual_chassis_id)),
    ):
        if obj:
            assignments.append({"kind": kind, **_link(obj)})

    ha_devices = []
    if group:
        for device in visible(Device, user).filter(device_redundancy_group=group).select_related("status").order_by(
            "device_redundancy_group_priority", "name", "pk"
        )[:30]:
            ha_devices.append({
                **_link(device), "priority": device.device_redundancy_group_priority,
                "status": device.status.name if device.status_id else "—",
            })

    member_queryset = visible(LoadBalancerPoolMember, user)
    member_queryset = member_queryset.filter(load_balancer_pool=pool) if pool else member_queryset.none()
    member_count = _status_summary(member_queryset)
    members = list(member_queryset.select_related("status").order_by("label", "pk")[:MEMBER_LIMIT])
    member_ips = _related(IPAddress, user, [m.ip_address_id for m in members])
    monitor_ids = [server.health_check_monitor_id, pool.health_check_monitor_id if pool else None]
    monitor_ids += [m.health_check_monitor_id for m in members]
    monitors = _related(HealthCheckMonitor, user, monitor_ids)

    visible_certs = visible(CertificateProfile, user)
    direct_certs = visible_certs.filter(virtual_servers=server)
    backend_certs = visible_certs.filter(load_balancer_pool_members__in=_ids(member_queryset))
    # Bound result size, but aggregate/expiry indicators still use all visible profiles.
    cert_queryset = visible_certs.filter(
        Q(pk__in=_ids(direct_certs)) | Q(pk__in=_ids(backend_certs))
    ).distinct()
    cert_total = cert_queryset.count()
    all_certs = list(cert_queryset.order_by(F("expiration_date").asc(nulls_last=True), "name", "pk")[:CERT_LIMIT])
    displayed_certs = {cert.pk: cert for cert in all_certs}
    direct_ids = set(direct_certs.filter(pk__in=displayed_certs).values_list("pk", flat=True))
    backend_ids = set(backend_certs.filter(pk__in=displayed_certs).values_list("pk", flat=True))
    member_cert_links = defaultdict(list)
    for member_pk, cert_pk in LoadBalancerPoolMemberCertificateProfileAssignment.objects.filter(
        load_balancer_pool_member_id__in=[m.pk for m in members],
        certificate_profile_id__in=displayed_certs.keys(),
    ).values_list("load_balancer_pool_member_id", "certificate_profile_id"):
        member_cert_links[member_pk].append(_link(displayed_certs[cert_pk]))

    member_cards = []
    for member in members:
        address = member_ips.get(member.ip_address_id)
        status = member.status.name if member.status_id else "Unspecified"
        badge = {"active": "green", "maintenance": "amber", "failed": "red"}.get(status.lower(), "neutral")
        own_monitor = monitors.get(member.health_check_monitor_id)
        inherited_monitor = monitors.get(pool.health_check_monitor_id) if pool else None
        # A configured but hidden member override must not look like the pool monitor.
        effective_monitor = own_monitor if member.health_check_monitor_id else inherited_monitor
        member_cards.append({
            **_link(member, label=member.label or (_listener(address, member.port) if address else "Pool member")),
            "listener": _listener(address, member.port), "ip_link": _link(address), "status": status, "badge": badge,
            "port": member.port, "ssl_offload": member.ssl_offload,
            "monitor": _monitor(effective_monitor),
            "monitor_source": "Member override" if member.health_check_monitor_id else "Inherited from pool",
            "certificate_links": member_cert_links[member.pk],
        })

    shared = visible(VirtualServer, user).filter(load_balancer_pool=pool).exclude(pk=server.pk) if pool else visible(
        VirtualServer, user
    ).none()
    shared_count = shared.count()
    shared_servers = list(shared.order_by("name", "pk")[:SHARED_LIMIT])
    shared_ips = _related(IPAddress, user, [s.vip_id for s in shared_servers])
    now = timezone.now()
    waf_links = []
    if apps.is_installed("waf_insights"):
        from waf_insights.services import links_for_lb
        waf_links = links_for_lb(server, user)
    return {
        "waf_links": waf_links,
        "id": server.pk, "name": server.name, "native_url": server.get_absolute_url(),
        "visual_url": reverse("plugins:lb_insights:visual", kwargs={"pk": server.pk}),
        "listener": _listener(vip, server.port), "vip": _link(vip), "dns": vip.dns_name if vip else "",
        "port": server.port, "enabled": server.enabled, "protocol": server.get_protocol_display() or "—",
        "layer": server.get_load_balancer_type_display() or "—", "ssl_offload": server.ssl_offload,
        "snat_type": server.get_source_nat_type_display() or "Unspecified", "snat_pool": _link(prefix, label=prefix.prefix if prefix else None),
        "tenant": _link(tenant), "assignments": assignments,
        "ha_strategy": group.get_failover_strategy_display() if group else "",
        "ha_devices": ha_devices,
        "last_updated": server.last_updated,
        "pool": {**_link(pool), "algorithm": pool.get_load_balancing_algorithm_display(),
                 "monitor": _monitor(monitors.get(pool.health_check_monitor_id))} if pool else None,
        "vs_monitor": _monitor(monitors.get(server.health_check_monitor_id)),
        "member_stats": member_count, "members": member_cards, "members_limited": member_count["total"] > MEMBER_LIMIT,
        "certificates": [_cert(cert, now, direct=cert.pk in direct_ids, backend=cert.pk in backend_ids) for cert in all_certs],
        "cert_total": cert_total, "certs_limited": cert_total > CERT_LIMIT,
        "shared_count": shared_count,
        "shared_servers": [
            {"name": s.name, "listener": _listener(shared_ips.get(s.vip_id), s.port), "enabled": s.enabled,
             "url": reverse("plugins:lb_insights:visual", kwargs={"pk": s.pk})}
            for s in shared_servers
        ],
    }
