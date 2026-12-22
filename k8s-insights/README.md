# Kubernetes Insights for Nautobot 3.1

A vendor-neutral, normalized Kubernetes inventory and visual dashboard backed by Nautobot's database, not a live Kubernetes API. An isolated lab Job populates example data. The dashboard is read-only and uses Nautobot object permissions for each record and its scope ancestors.

## Install

Copy this entire `k8s-insights/` directory into your Nautobot Docker build context and add the following before the final unprivileged user in the Dockerfile:

```dockerfile
USER root
COPY k8s-insights /tmp/k8s-insights
RUN python -m pip install --no-deps /tmp/k8s-insights
USER nautobot
```

Append `"k8s_insights"` to your existing `PLUGINS` list (no additional plugin config). Rebuild and recreate the web and worker containers from the same image, then run `nautobot-server post_upgrade`. This app defines its own models and includes migration `0001_initial`; the migration must be applied before importing data. For VM installations use `pip install --no-deps ./k8s-insights` in the Nautobot Python environment.

Verify the module is installed:

```bash
docker exec nautobot-docker-compose-nautobot-1 python -c 'import k8s_insights; print(k8s_insights.__file__)'
docker exec nautobot-docker-compose-nautobot-1 nautobot-server post_upgrade
```

## Load the fictitious lab

Synchronize Git Jobs, then run **Kubernetes Lab → Import Kubernetes lab from Git**. Dry run is enabled by default; disable it to persist. The app must be enabled and migrated first. `data/kubernetes-lab.yaml` describes the two lab clusters and their namespaces, workload replicas, template containers, services, ingresses and policies. Creation is deterministic, transactional and idempotent on unchanged records; conflicts abort rather than overwrite records. No gateway/cluster calls, credentials, actual secrets, external images or network connections.

| Inventory | Count |
|---|---:|
| Clusters | 2 |
| Namespaces | 10 |
| Deployments / StatefulSets / DaemonSets (workloads) | 32 |
| Pods | 90 |
| Ready / not ready / pending / failed | 81 / 5 / 2 / 2 |
| Containers | 132 |
| Services / Ingresses / NetworkPolicies | 26 / 4 / 30 |

The test data includes simulated CrashLoopBackOff, ImagePullBackOff, OOMKilled, Pending and Failed states. Addresses use documentation ranges; registry and ingress names end in .example. The two clusters may intentionally reuse pod/service IPs; IPs are scoped within the cluster, not global IPAM.

## Dashboard

Open **Kubernetes → Insights Dashboard**, or `/plugins/k8s-insights/`. Scope by cluster and namespace, filter by health/workload, search by pod name, image, node or exact IP. Namespace and workload cards, pod table, container states, restarts and replica readiness help identify recorded problems. Select a pod to see:
- Ingress host/path → Service with selector and ports → Pod and its workload.
- Container images, recorded state, readiness, restarts and ports.
- Separate ingress/egress policy selections, declared peer alternatives and port rules, and a bounded sample of visible selector-matching peers from the same cluster. IPBlocks and exceptions are declarations only.

`KubeCluster`, `KubeNamespace`, `KubeWorkload`, `KubePod`, `KubeContainer`, `KubeService`, `KubeIngress` and `KubeNetworkPolicy` are persisted models with UUID identities. **Kubernetes → Inventory** lists and opens their recorded data. Names are unique within Kubernetes scope, and pods are not represented as global DCIM devices. Not a replacement for the Kubernetes API or CNI.

### Network policy semantics

The app evaluates Kubernetes LabelSelectors (matchLabels and In/NotIn/Exists/DoesNotExist, with AND semantics), including same-namespace pod selectors and namespace/pod selectors combined. An empty pod selector matches all pods in its namespace. Service selectors are simple label maps; an empty Service selector doesn't select pods automatically. Policy types default to Ingress, plus Egress when egress rules exist. Empty direction rules contribute no allows from that policy; other policies can still contribute rules. Missing peer or port lists in a rule mean all peers or ports. No visible selecting policy is not proof of unrestricted access.

Ingress routes and Service selectors are configuration relationships, not EndpointSlice readiness or proven application traffic. Peer samples are bounded to the first 1,000 visible pods per cluster (up to five links per peer). Effective connectivity requires both directions, CNI enforcement, actual endpoints, NAT, other platform policies, etc. No packet verdict, live metrics, traffic history, network simulation, secrets retrieval, cluster mutation or production integration is provided.

References: [Kubernetes NetworkPolicies](https://kubernetes.io/docs/concepts/services-networking/network-policies/) and [Kubernetes Ingress](https://kubernetes.io/docs/concepts/services-networking/ingress/).

## Permissions

Grant view permissions on the desired `k8s_insights` model objects (including cluster/namespace ancestors; containers additionally require their pod). Dashboard access requires cluster and pod view permission. Each related model is independently restricted. Policy/health summaries count visible records; missing or restricted objects are omitted. For the demo, an administrator can use all views. The Git Job requires the standard run-job permission. This app's UI is read-only; a future connector/job can populate the normalized models without modifying the UI.

CI verifies app migration, imported model relationships, rendering, selector semantics, filters, object permissions, idempotency, dry run and actual Git job loader/registration on Nautobot 3.1.8 with PostgreSQL and MySQL.
