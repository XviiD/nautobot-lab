"""Transactional fictitious WAF inventory, no external calls or live credentials."""
from collections import Counter
from datetime import date,datetime
from ipaddress import ip_address,ip_network
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from django.db import transaction
from nautobot.apps.jobs import BooleanVar,Job

from .load_balancer_lab import ensure

name = "WAF Lab"
SOURCE=Path(__file__).resolve().parents[1]/"data"/"waf-lab.yaml"


def lab_name(value):
    if not isinstance(value,str) or not value.startswith("WAF-LAB-"):
        raise ValueError("Only WAF-LAB objects are permitted.")
    return value


def validate(data):
    if data["schema_version"]!=1:
        raise ValueError("Unsupported WAF lab schema.")
    gateways=set()
    for g in data["gateways"]:
        n=lab_name(g["name"])
        if n in gateways or g["source"]!="lab":
            raise ValueError("Duplicate gateway or invalid source.")
        gateways.add(n)
        instances=set()
        for i in g["instances"]:
            if i["name"] in instances or ip_address(i["address"]) not in ip_network("203.0.113.0/24"):
                raise ValueError("Invalid lab instance.")
            instances.add(i["name"])
    policies=set()
    for p in data["policies"]:
        n=lab_name(p["name"])
        if n in policies or p["source"]!="lab":
            raise ValueError("Duplicate policy or invalid source.")
        policies.add(n)
    endpoints=set()
    for e in data["endpoints"]:
        lab_name(e["name"])
        key=(e["gateway"],e["hostname"])
        if key in endpoints or e["gateway"] not in gateways or (e["policy"] and e["policy"] not in policies):
            raise ValueError("Duplicate endpoint or invalid mapping.")
        if not e["hostname"].endswith(".lab.example"):
            raise ValueError("Non-lab host.")
        if e["lb_virtual_server"] and (e["lb_tenant"]!="LB-LAB" or not e["lb_virtual_server"].startswith("LB-LAB-")):
            raise ValueError("Non-lab virtual server.")
        endpoints.add(key)
        paths=set()
        for r in e["routes"]:
            parsed=urlsplit(r["upstream"])
            if (parsed.scheme not in ("http","https") or not parsed.hostname or not parsed.hostname.endswith(".lab.example")
                    or parsed.username or parsed.password or parsed.query or parsed.fragment or r["path"] in paths):
                raise ValueError("Non-lab upstream or duplicate path.")
            if r.get("cluster") and (not r["cluster"].startswith("K8S-LAB-") or not r["ingress_host"].endswith(".lab.example")):
                raise ValueError("Non-lab Kubernetes mapping.")
            paths.add(r["path"])
    return data


def sync_inventory(data):
    try:
        from waf_insights.models import WafGateway,WafInstance,WafPolicy,WafEndpoint,WafRoute
    except ImportError as exc:
        raise RuntimeError("Install and enable waf_insights before importing WAF lab.") from exc
    counts=Counter()
    gw={}
    for row in data["gateways"]:
        fields={k:v for k,v in row.items() if k not in ("name","instances")}
        fields["observed_at"]=datetime.fromisoformat(fields["observed_at"])
        obj=ensure(WafGateway,{"name":row["name"]},fields,counts)
        gw[row["name"]]=obj
        for instance in row["instances"]:
            ensure(WafInstance,{"gateway":obj,"name":instance["name"]},{k:v for k,v in instance.items() if k!="name"},counts)
    policy={}
    for row in data["policies"]:
        policy[row["name"]]=ensure(WafPolicy,{"name":row["name"]},{k:v for k,v in row.items() if k!="name"},counts)
    for row in data["endpoints"]:
        fields={k:v for k,v in row.items() if k not in ("gateway","hostname","policy","routes")}
        fields["policy"]=policy.get(row["policy"])
        fields["cert_expires"]=date.fromisoformat(fields["cert_expires"]) if fields["cert_expires"] else None
        obj=ensure(WafEndpoint,{"gateway":gw[row["gateway"]],"hostname":row["hostname"]},fields,counts)
        for route in row["routes"]:
            ensure(WafRoute,{"endpoint":obj,"path":route["path"]},{k:v for k,v in route.items() if k!="path"},counts)
    return counts


def import_inventory(*,dry_run=True,path=SOURCE):
    data=validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    with transaction.atomic():
        counts=sync_inventory(data)
        if dry_run:
            transaction.set_rollback(True)
    return counts


class ImportWafLab(Job):
    class Meta:
        name="Import WAF lab from Git"
        description="Populate fictitious WAF gateways, applications, policies and topology."

    dry_run=BooleanVar(default=True,label="Dry run (roll back changes)")

    def run(self,dry_run=True):
        counts=import_inventory(dry_run=dry_run)
        self.logger.info("%s: %s","Dry run" if dry_run else "Import",dict(counts) or "No changes")
        return dict(counts)
