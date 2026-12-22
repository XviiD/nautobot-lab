"""Populate native VPN models with isolated documented-address sample data."""
from collections import Counter
from ipaddress import ip_network
from pathlib import Path
import re

import yaml
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from nautobot.apps.jobs import BooleanVar, Job

from .load_balancer_lab import ensure

SOURCE = Path(__file__).resolve().parents[1] / "data" / "vpn-lab.yaml"
MARKER = "Fictitious VPN-LAB inventory (vpn-lab.yaml)"
name = "VPN Lab"
STATUSES = {"up": ("VPN-LAB Up", "4caf50"), "down": ("VPN-LAB Down", "f44336"),
            "maintenance": ("VPN-LAB Maintenance", "ff9800")}
RANGES = [ip_network("198.51.100.0/24"), ip_network("203.0.113.0/24")]


def lab_name(key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9-]+", key):
        raise ValueError(f"Invalid lab identifier: {key!r}")
    return f"VPN-LAB-{key}"


def load_inventory(path=SOURCE):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if (data.get("schema_version"), data.get("namespace"), data.get("tenant")) != (1, "VPN-LAB", "VPN-LAB"):
        raise ValueError("Invalid VPN lab scope")
    networks, names, fqdn = [], set(), set()
    for key, row in data["endpoints"].items():
        lab_name(key)
        network = ip_network(row["prefix"])
        if network.version != 4 or not any(network.subnet_of(r) for r in RANGES) or any(network.overlaps(n) for n in networks):
            raise ValueError(f"Invalid or overlapping lab network: {network}")
        if row["fqdn"] != f"vpn-{key}.lab.example" or row["fqdn"] in fqdn or row["kind"] not in ("hub", "branch"):
            raise ValueError("Only unique fictitious lab endpoints permitted")
        networks.append(network)
        fqdn.add(row["fqdn"])
    for row in data["tunnels"]:
        lab_name(row["name"])
        if (row["name"] in names or row["a"] == row["z"] or
                not {row["a"], row["z"]} <= data["endpoints"].keys() or row["status"] not in STATUSES or
                row["vpn"] not in ("wan-primary", "wan-backup") or row["profile"] not in ("standard", "partner")):
            raise ValueError(f"Invalid tunnel: {row}")
        names.add(row["name"])
    return data


def scope(model, label, content_type, counts):
    item = ensure(model, {"name": label}, {"description": MARKER}, counts)
    if not item.content_types.filter(pk=content_type.pk).exists():
        item.content_types.add(content_type)
        counts[f"{model.__name__} content type assigned"] += 1
    return item


def sync_inventory(data):
    from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer
    from nautobot.extras.models import Role, Status
    from nautobot.ipam.models import Namespace, Prefix
    from nautobot.tenancy.models import Tenant
    from nautobot.vpn.models import (VPN, VPNPhase1Policy, VPNPhase2Policy, VPNProfile,
                                     VPNProfilePhase1PolicyAssignment, VPNProfilePhase2PolicyAssignment,
                                     VPNTunnel, VPNTunnelEndpoint)

    counts = Counter()
    active = Status.objects.get(name="Active")
    tenant = ensure(Tenant, {"name": "VPN-LAB"}, {"description": MARKER}, counts)
    ns = ensure(Namespace, {"name": "VPN-LAB"}, {"description": MARKER, "tenant": tenant}, counts)
    Namespace.objects.select_for_update().get(pk=ns.pk)
    tunnel_ct = ContentType.objects.get_for_model(VPNTunnel)
    statuses = {}
    for key, (label, color) in STATUSES.items():
        status = ensure(Status, {"name": label}, {"description": MARKER, "color": color}, counts)
        if not status.content_types.filter(pk=tunnel_ct.pk).exists():
            status.content_types.add(tunnel_ct)
            counts["Status content type assigned"] += 1
        statuses[key] = status

    device_ct = ContentType.objects.get_for_model(Device)
    location_type = scope(LocationType, lab_name("site-type"), device_ct, counts)
    role = scope(Role, lab_name("gateway-role"), device_ct, counts)
    mfr = ensure(Manufacturer, {"name": lab_name("simulated")}, {"description": MARKER}, counts)
    dtype = ensure(DeviceType, {"manufacturer": mfr, "model": "VPN-LAB Gateway"}, {"comments": MARKER}, counts)
    ep_roles = {kind: scope(Role, lab_name(kind), ContentType.objects.get_for_model(VPNTunnelEndpoint), counts)
                for kind in ("hub", "branch")}

    profiles = {}
    for key, auth, life in (("standard", "Certificate", 28800), ("partner", "PSK", 14400)):
        fields = {"tenant": tenant, "description": MARKER}
        p1 = ensure(VPNPhase1Policy, {"name": lab_name(key + "-ike")}, {
            **fields, "ike_version": "IKEv2", "encryption_algorithm": ["AES-256-CBC"],
            "integrity_algorithm": ["SHA256"], "dh_group": ["19"], "lifetime_seconds": life,
            "authentication_method": auth}, counts)
        p2 = ensure(VPNPhase2Policy, {"name": lab_name(key + "-ipsec")}, {
            **fields, "encryption_algorithm": ["AES-256-GCM"], "pfs_group": ["19"], "lifetime": 3600}, counts)
        profile = ensure(VPNProfile, {"name": lab_name(key)}, {
            **fields, "keepalive_enabled": True, "keepalive_interval": 10, "keepalive_retries": 3,
            "nat_traversal": True}, counts)
        ensure(VPNProfilePhase1PolicyAssignment, {"vpn_profile": profile, "vpn_phase1_policy": p1}, {}, counts)
        ensure(VPNProfilePhase2PolicyAssignment, {"vpn_profile": profile, "vpn_phase2_policy": p2}, {}, counts)
        profiles[key] = profile

    vpns = {key: ensure(VPN, {"name": lab_name(key)}, {
        "tenant": tenant, "description": MARKER, "service_type": "ipsec", "vpn_id": lab_name(key),
        "vpn_profile": profiles["standard"]}, counts) for key in ("wan-primary", "wan-backup")}
    endpoints = {}
    for key, row in data["endpoints"].items():
        site = ensure(Location, {"name": lab_name(key), "parent": None}, {
            "location_type": location_type, "status": active, "tenant": tenant, "description": MARKER}, counts)
        device = ensure(Device, {"name": lab_name(key + "-gw")}, {
            "device_type": dtype, "location": site, "role": role, "tenant": tenant, "status": active, "comments": MARKER}, counts)
        cidr = ip_network(row["prefix"])
        prefix = ensure(Prefix, {"namespace": ns, "network": str(cidr.network_address), "prefix_length": cidr.prefixlen}, {
            "status": active, "tenant": tenant, "type": "network", "description": f"{MARKER}: {key}"}, counts)
        # Native endpoint names aren't unique; use dedicated FQDN and verify ownership.
        endpoint = ensure(VPNTunnelEndpoint, {"source_fqdn": row["fqdn"]}, {
            "tenant": tenant, "device": device, "role": ep_roles[row["kind"]]}, counts)
        current = set(endpoint.protected_prefixes.values_list("pk", flat=True))
        if current and current != {prefix.pk}:
            raise ValueError("Existing endpoint selector conflict; no records overwritten")
        if not current:
            endpoint.protected_prefixes.add(prefix)
            counts["Endpoint protected prefix assigned"] += 1
        endpoints[key] = endpoint
    for i, row in enumerate(data["tunnels"], 1):
        ensure(VPNTunnel, {"name": lab_name(row["name"])}, {
            "description": MARKER, "tenant": tenant, "vpn": vpns[row["vpn"]],
            "vpn_profile": profiles[row["profile"]], "tunnel_id": f"LAB-{i:03d}",
            "encapsulation": "IPsec-Tunnel", "status": statuses[row["status"]],
            "endpoint_a": endpoints[row["a"]], "endpoint_z": endpoints[row["z"]]}, counts)
    return counts


def import_inventory(*, dry_run=True, path=SOURCE):
    data = load_inventory(path)
    with transaction.atomic():
        counts = sync_inventory(data)
        if dry_run:
            transaction.set_rollback(True)
    return counts


class ImportVPNLab(Job):
    class Meta:
        name = "Import VPN lab from Git"
        description = "Create isolated fictitious native VPN tunnels, endpoints and crypto profiles."

    dry_run = BooleanVar(default=True, label="Dry run (roll back changes)")

    def run(self, dry_run=True):
        counts = import_inventory(dry_run=dry_run)
        self.logger.info("%s: %s", "Dry run" if dry_run else "Import", dict(counts) or "No changes")
        return dict(counts)
