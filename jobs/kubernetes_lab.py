"""Generate deterministic, isolated Kubernetes inventory. No cluster API calls."""
from collections import Counter
from pathlib import Path
import re

import yaml
from django.db import transaction
from nautobot.apps.jobs import BooleanVar, Job

from .load_balancer_lab import ensure

name = "Kubernetes Lab"
SOURCE = Path(__file__).resolve().parents[1] / "data" / "kubernetes-lab.yaml"
MARKER = "Fictitious Kubernetes inventory from kubernetes-lab.yaml; not live."


def token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", value):
        raise ValueError(f"Invalid lab name: {value!r}")
    return value


def load_inventory(path=SOURCE):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data["schema_version"] != 1 or not data["clusters"] or not data["namespaces"]:
        raise ValueError("Invalid lab schema")
    cluster_names = set()
    for cluster in data["clusters"]:
        cname = cluster["name"]
        if not cname.startswith("K8S-LAB-") or cname in cluster_names:
            raise ValueError("Only unique K8S-LAB cluster names permitted")
        cluster_names.add(cname)
    valid_faults = set()
    total_pods, total_services = 0, 0
    for ns, row in data["namespaces"].items():
        token(ns)
        names, services = set(), {}
        for w in row["workloads"]:
            token(w["name"])
            if w["name"] in names or not 1 <= w["replicas"] <= 20 or not 1 <= w["port"] <= 65535:
                raise ValueError("Invalid workload")
            names.add(w["name"])
            total_pods += w["replicas"]
            for i in range(1, w["replicas"] + 1):
                valid_faults.add(f"{ns}/{w['name']}/{i}")
        for svc in row["services"]:
            token(svc["name"])
            if svc["name"] in services or svc["selector"].get("app") not in names:
                raise ValueError("Invalid lab service")
            services[svc["name"]] = {p["port"] for p in svc["ports"]}
            total_services += 1
        for ingress in row["ingresses"]:
            token(ingress["name"])
            for route in ingress["routes"]:
                if (route["service"] not in services or route["service_port"] not in services[route["service"]]
                        or not route["host"].endswith(".lab.example")):
                    raise ValueError("Invalid or non-fictitious ingress backend")
    if total_pods > 250 or total_services > 250:
        raise ValueError("Lab IP allocation exceeds documentation ranges")
    faults = {"Pending", "CrashLoopBackOff", "ImagePullBackOff", "OOMKilled", "Failed"}
    for cluster in data["clusters"]:
        if set(cluster["faults"]) - valid_faults or set(cluster["faults"].values()) - faults:
            raise ValueError("Invalid lab pod fault")
    return data


def sync_inventory(data):
    try:
        from k8s_insights.models import (KubeCluster, KubeNamespace, KubeWorkload, KubePod, KubeContainer,
            KubeService, KubeIngress, KubeNetworkPolicy)
    except ImportError as exc:
        raise RuntimeError("Install and enable k8s_insights before importing Kubernetes lab.") from exc

    counts = Counter()
    for cluster_data in data["clusters"]:
        cluster = ensure(KubeCluster, {"name":cluster_data["name"]}, {
            "version":cluster_data["version"], "platform":cluster_data["platform"],
            "source":"lab", "description":MARKER}, counts)
        KubeCluster.objects.select_for_update().get(pk=cluster.pk)
        pod_index = service_index = 0
        for ns_name, ns_data in data["namespaces"].items():
            labels = {**ns_data["labels"], "kubernetes.io/metadata.name":ns_name}
            ns = ensure(KubeNamespace, {"cluster":cluster, "name":ns_name}, {"labels":labels}, counts)
            for w in ns_data["workloads"]:
                workload = ensure(KubeWorkload, {"namespace":ns,"name":w["name"],"kind":w["kind"]},
                    {"desired_replicas":w["replicas"], "labels":{"app":w["name"]}}, counts)
                for i in range(1, w["replicas"]+1):
                    pod_index += 1
                    failure = cluster_data["faults"].get(f"{ns_name}/{w['name']}/{i}", "")
                    phase = "Pending" if failure == "Pending" else "Failed" if failure == "Failed" else "Running"
                    pod = ensure(KubePod, {"namespace":ns, "name":f"{w['name']}-{i:02d}"}, {
                        "workload":workload, "labels":{"app":w["name"],"tier":ns_data["labels"]["zone"]},
                        "phase":phase, "ready":not failure, "reason":failure,
                        "node":"" if phase=="Pending" else f"{cluster.name.lower()}-worker-{1+(pod_index%3)}",
                        "ip_address":None if phase=="Pending" else f"198.51.100.{pod_index}"}, counts)
                    state = ("Waiting" if failure in ("Pending","CrashLoopBackOff","ImagePullBackOff") else
                             "Terminated" if failure in ("OOMKilled","Failed") else "Running")
                    ensure(KubeContainer, {"pod":pod,"name":w["name"]}, {
                        "image":f"registry.lab.example/{ns_name}/{w['name']}:1.4.{i%3}",
                        "state":state,"ready":not failure,"reason":failure,
                        "restart_count":8 if failure=="CrashLoopBackOff" else 3 if failure=="OOMKilled" else 0,
                        "ports":[{"port":w["port"],"protocol":protocol} for protocol in w.get("protocols",["TCP"])]}, counts)
                    if w["sidecar"]:
                        ensure(KubeContainer, {"pod":pod,"name":"telemetry-sidecar"}, {
                            "image":"registry.lab.example/platform/telemetry:2.1",
                            "state":"Waiting" if phase=="Pending" else "Terminated" if phase=="Failed" else "Running",
                            "ready":phase=="Running","reason":failure if phase!="Running" else "",
                            "restart_count":0,"ports":[{"port":15090,"protocol":"TCP"}]}, counts)
            for svc in ns_data["services"]:
                service_index += 1
                ensure(KubeService, {"namespace":ns,"name":svc["name"]}, {
                    "selector":svc["selector"],"ports":svc["ports"],"service_type":"ClusterIP",
                    "cluster_ip":f"192.0.2.{service_index}"}, counts)
            for ingress in ns_data["ingresses"]:
                ensure(KubeIngress, {"namespace":ns,"name":ingress["name"]}, {
                    "ingress_class":ingress["class"],"tls":ingress["tls"],"routes":ingress["routes"]}, counts)
            for policy in ns_data["policies"]:
                ensure(KubeNetworkPolicy, {"namespace":ns,"name":policy["name"]}, {
                    "pod_selector":policy["podSelector"],"policy_types":policy["policyTypes"],
                    "ingress":policy["ingress"],"egress":policy["egress"]}, counts)
    return counts


def import_inventory(*, dry_run=True, path=SOURCE):
    data = load_inventory(path)
    with transaction.atomic():
        counts = sync_inventory(data)
        if dry_run:
            transaction.set_rollback(True)
    return counts


class ImportKubernetesLab(Job):
    class Meta:
        name = "Import Kubernetes lab from Git"
        description = "Generate fictitious clusters, workloads, pods, containers and network policies."

    dry_run = BooleanVar(default=True, label="Dry run (roll back changes)")

    def run(self, dry_run=True):
        counts = import_inventory(dry_run=dry_run)
        self.logger.info("%s: %s", "Dry run" if dry_run else "Import", dict(counts) or "No changes")
        return dict(counts)
