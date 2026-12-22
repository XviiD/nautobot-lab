"""Populate the native Nautobot 3.x Load Balancers inventory with fictitious data."""
from collections import Counter
from datetime import datetime
from ipaddress import ip_interface, ip_network
from pathlib import Path
import re

import yaml
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from nautobot.apps.jobs import BooleanVar, Job

SOURCE = Path(__file__).resolve().parents[1] / "data" / "load-balancer-lab.yaml"
MARKER = "Fictitious LB-LAB inventory (load-balancer-lab.yaml)"
# Nautobot uses a module-level name as the Job grouping label. This must
# be a string, never a helper function.
name = "Load Balancer Lab"
TEST_NETWORKS = tuple(ip_network(value) for value in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"))


def lab_name(key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9-]+", key):
        raise ValueError(f"Invalid LB-LAB identifier: {key!r}")
    return f"LB-LAB-{key}"


def load_inventory(path=SOURCE):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if (data.get("schema_version") != 1 or data.get("namespace") != "LB-LAB"
            or data.get("tenant") != "LB-LAB"):
        raise ValueError("Expected schema_version 1 and isolated LB-LAB namespace and tenant")
    prefixes = [ip_network(cidr, strict=True) for cidr in data["prefixes"].values()]
    for idx, prefix in enumerate(prefixes):
        if prefix.version != 4 or not any(prefix.subnet_of(net) for net in TEST_NETWORKS):
            raise ValueError(f"Prefix outside reserved documentation ranges: {prefix}")
        if any(prefix.overlaps(other) for other in prefixes[:idx]):
            raise ValueError(f"Overlapping lab prefixes: {prefix}")
    seen_hosts = set()
    for key, row in data["addresses"].items():
        lab_name(key)
        address = ip_interface(row["ip"])
        if (address.version != 4 or address.network.prefixlen != 32
                or sum(address.ip in prefix for prefix in prefixes) != 1
                or address.ip in seen_hosts):
            raise ValueError(f"Expected a unique /32 inside a lab prefix: {address}")
        if not row["dns"].endswith(".example"):
            raise ValueError("Only fictitious .example DNS names are permitted")
        seen_hosts.add(address.ip)
    return data


def ensure(model, lookup, fields, counts, *, create=None):
    """Create missing sample objects; reject collisions instead of overwriting."""
    try:
        obj = model.objects.get(**lookup)
    except model.DoesNotExist:
        obj = model(**(create if create is not None else {**lookup, **fields}))
        obj.validated_save()
        counts[f"{model.__name__} created"] += 1
        return obj
    except model.MultipleObjectsReturned as exc:
        raise ValueError(f"Ambiguous {model.__name__} lab identity: {lookup}") from exc
    for field, value in fields.items():
        if getattr(obj, field) != value:
            raise ValueError(f"{model.__name__} {obj}: existing {field} differs; no records overwritten")
    return obj


def ensure_scope(model, label, content_type, counts):
    obj = ensure(model, {"name": label}, {"description": MARKER}, counts)
    if not obj.content_types.filter(pk=content_type.pk).exists():
        obj.content_types.add(content_type)
        counts[f"{model.__name__} content type assigned"] += 1
    return obj


def sync_inventory(data):
    # Load these models lazily so other lab jobs still load on older Nautobot.
    try:
        from nautobot.load_balancers.models import (
            CertificateProfile, HealthCheckMonitor, LoadBalancerPool,
            LoadBalancerPoolMember, LoadBalancerPoolMemberCertificateProfileAssignment,
            VirtualServer, VirtualServerCertificateProfileAssignment,
        )
    except ImportError as exc:
        raise RuntimeError("The native Load Balancers data model requires Nautobot 3.0 or later") from exc

    from nautobot.dcim.models import Device, DeviceRedundancyGroup, DeviceType, Location, LocationType, Manufacturer
    from nautobot.extras.models import Role, Status
    from nautobot.ipam.models import IPAddress, Namespace, Prefix
    from nautobot.tenancy.models import Tenant

    counts = Counter()
    active = Status.objects.get(name="Active")
    tenant = ensure(Tenant, {"name": data["tenant"]}, {"description": MARKER}, counts)
    namespace = ensure(Namespace, {"name": data["namespace"]},
                       {"description": MARKER, "tenant": tenant}, counts)
    Namespace.objects.select_for_update().get(pk=namespace.pk)

    # Dedicated simulated DCIM appliance HA pair, not real device records.
    device_ct = ContentType.objects.get_for_model(Device)
    location_type = ensure_scope(LocationType, lab_name("datacenter-type"), device_ct, counts)
    role = ensure_scope(Role, lab_name("load-balancer-role"), device_ct, counts)
    appliances = data["appliances"]
    location = ensure(Location, {"name": lab_name(appliances["location"]), "parent": None},
                      {"location_type": location_type, "status": active, "tenant": tenant, "description": MARKER},
                      counts)
    manufacturer = ensure(Manufacturer, {"name": lab_name("f5")}, {"description": MARKER}, counts)
    device_type = ensure(DeviceType, {"manufacturer": manufacturer, "model": "LB-LAB BIG-IP VE"},
                         {"comments": MARKER}, counts)
    ha = ensure(DeviceRedundancyGroup, {"name": lab_name(appliances["redundancy_group"])},
                {"status": active, "description": MARKER, "failover_strategy": "active-passive"}, counts)
    for row in appliances["devices"]:
        ensure(Device, {"name": lab_name(row["name"])},
               {"device_type": device_type, "location": location, "role": role, "tenant": tenant,
                "status": active, "device_redundancy_group": ha,
                "device_redundancy_group_priority": row["priority"], "comments": MARKER}, counts)

    prefixes = {}
    for key, cidr in data["prefixes"].items():
        network = ip_network(cidr)
        lookup = {"namespace": namespace, "network": str(network.network_address), "prefix_length": network.prefixlen}
        prefixes[key] = ensure(Prefix, lookup, {
            "status": active, "tenant": tenant, "type": "network", "description": f"{MARKER}: {key}",
        }, counts)

    addresses = {}
    for key, row in data["addresses"].items():
        val = ip_interface(row["ip"])
        parent = next(prefixes[n] for n, cidr in data["prefixes"].items() if val.ip in ip_network(cidr))
        fields = {"status": active, "tenant": tenant, "parent": parent,
                  "description": f"{MARKER}: {key}", "dns_name": row["dns"], "mask_length": val.network.prefixlen}
        addresses[key] = ensure(IPAddress, {"parent__namespace": namespace, "host": str(val.ip)}, fields, counts,
                                create={**fields, "address": str(val), "namespace": namespace})

    monitors = {}
    for key, row in data["monitors"].items():
        monitors[key] = ensure(HealthCheckMonitor, {"name": lab_name(key)},
            {"health_check_type": row["type"], "port": row["port"], "interval": row["interval"],
             "retry": row["retry"], "timeout": row["timeout"], "tenant": tenant}, counts)

    profiles = {}
    for key, row in data["certificate_profiles"].items():
        profiles[key] = ensure(CertificateProfile, {"name": lab_name(key)}, {
            "certificate_type": row["type"], "expiration_date": datetime.fromisoformat(row["expires"]),
            "tenant": tenant, "certificate_file_path": "", "key_file_path": "", "chain_file_path": "",
        }, counts)

    pools = {}
    for key, row in data["pools"].items():
        pool = pools[key] = ensure(LoadBalancerPool, {"name": lab_name(key)}, {
            "load_balancing_algorithm": row["algorithm"], "health_check_monitor": monitors[row["monitor"]],
            "tenant": tenant,
        }, counts)
        for member in row["members"]:
            obj = ensure(LoadBalancerPoolMember, {
                "load_balancer_pool": pool, "ip_address": addresses[member["address"]], "port": member["port"],
            }, {
                "label": lab_name(member["address"]), "tenant": tenant,
                "status": Status.objects.get(name=member["status"]),
                "ssl_offload": False,
            }, counts)
            for profile in member.get("certificate_profiles", []):
                ensure(LoadBalancerPoolMemberCertificateProfileAssignment,
                       {"load_balancer_pool_member": obj, "certificate_profile": profiles[profile]}, {}, counts)

    for key, row in data["virtual_servers"].items():
        vs = ensure(VirtualServer, {"name": lab_name(key)}, {
            "vip": addresses[row["vip"]], "port": row["port"], "protocol": row["protocol"],
            "load_balancer_type": row["type"], "load_balancer_pool": pools[row["pool"]],
            "device_redundancy_group": ha, "tenant": tenant,
            "source_nat_type": row["source_nat_type"],
            "source_nat_pool": prefixes[row["source_nat_pool"]] if row.get("source_nat_pool") else None,
            "ssl_offload": row["ssl_offload"], "enabled": row["enabled"],
        }, counts)
        for profile in row.get("certificate_profiles", []):
            ensure(VirtualServerCertificateProfileAssignment,
                   {"virtual_server": vs, "certificate_profile": profiles[profile]}, {}, counts)
    return counts


def import_inventory(*, dry_run=True, path=SOURCE):
    data = load_inventory(path)
    with transaction.atomic():
        counts = sync_inventory(data)
        if dry_run:
            transaction.set_rollback(True)
    return counts


class ImportLoadBalancerLab(Job):
    class Meta:
        name = "Import load balancer lab from Git"
        description = "Create isolated fictitious F5-style inventory in Nautobot's native Load Balancers models."

    dry_run = BooleanVar(default=True, label="Provläge (rulla tillbaka ändringar)")

    def run(self, dry_run=True):
        counts = import_inventory(dry_run=dry_run)
        self.logger.info("%s: %s", "Provläge" if dry_run else "Import", dict(counts) or "Inga objektändringar")
        return dict(counts)
