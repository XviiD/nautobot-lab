"""Permission-scoped inventory projections for dashboards and inventory pages."""
from collections import defaultdict
from ipaddress import ip_address
from uuid import UUID

from django.db.models import Count, Q, Sum
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils.http import urlencode

from . import policy
from .models import (KubeCluster, KubeNamespace, KubeWorkload, KubePod, KubeContainer,
                     KubeService, KubeIngress, KubeNetworkPolicy)

PAGE_SIZE = 25
MODELS = {
    "kubecluster": ("Clusters", KubeCluster),
    "kubenamespace": ("Namespaces", KubeNamespace),
    "kubeworkload": ("Workloads", KubeWorkload),
    "kubepod": ("Pods", KubePod),
    "kubecontainer": ("Containers", KubeContainer),
    "kubeservice": ("Services", KubeService),
    "kubeingress": ("Ingresses", KubeIngress),
    "kubenetworkpolicy": ("Network policies", KubeNetworkPolicy),
}
HEALTH = {
    "healthy": ("Ready", "green", Q(phase="Running", ready=True)),
    "degraded": ("Not ready", "amber", Q(phase="Running", ready=False)),
    "pending": ("Pending", "amber", Q(phase="Pending")),
    "failed": ("Failed", "red", Q(phase="Failed")),
}
OTHER = ~Q(phase__in=["Running", "Pending", "Failed"])


def visible(model, user):
    return model.objects.restrict(user, "view")


def ids(qs, field="pk"):
    return qs.order_by().values(field)


def scope(model, user):
    """Require the object and its scope ancestors to be independently visible."""
    qs = visible(model, user)
    if model is KubeCluster:
        return qs
    if model is KubeNamespace:
        return qs.filter(cluster_id__in=ids(scope(KubeCluster, user)))
    if model is KubeContainer:
        return qs.filter(pod_id__in=ids(scope(KubePod, user)))
    return qs.filter(namespace_id__in=ids(scope(KubeNamespace, user)))


def uuid_or_none(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


def link(obj):
    return {"label": obj.name, "url": obj.get_absolute_url()} if obj else None


def health(pod):
    if pod.phase == "Running":
        return "healthy" if pod.ready else "degraded"
    return {"Pending":"pending","Failed":"failed"}.get(pod.phase, "other")


def status(pod):
    key = health(pod)
    return {"key":key, "label":HEALTH[key][0] if key in HEALTH else pod.phase or "Unknown",
            "badge":HEALTH[key][1] if key in HEALTH else "neutral"}


def filters_and_pods(user, params):
    fields = ("cluster", "namespace", "workload", "q", "health")
    filters = {k: (params.get(k) or "").strip()[:120] for k in fields}
    ns = scope(KubeNamespace, user)
    if filters["cluster"]:
        pk = uuid_or_none(filters["cluster"])
        ns = ns.filter(cluster_id=pk) if pk else ns.none()
    if filters["namespace"]:
        pk = uuid_or_none(filters["namespace"])
        ns = ns.filter(pk=pk) if pk else ns.none()
    pods = scope(KubePod, user).filter(namespace_id__in=ids(ns))
    if filters["workload"]:
        pk=uuid_or_none(filters["workload"])
        pods=pods.filter(workload_id=pk,workload_id__in=ids(scope(KubeWorkload,user))) if pk else pods.none()
    if filters["health"] in HEALTH:
        pods = pods.filter(HEALTH[filters["health"]][2])
    elif filters["health"] == "other":
        pods = pods.filter(OTHER)
    elif filters["health"]:
        filters["health"] = ""
    if filters["q"]:
        q = filters["q"].lower()
        # Explicit LOWER rather than relying on a database's LIKE collation.
        work = scope(KubeWorkload, user).alias(search_name=Lower("name")).filter(search_name__contains=q)
        containers = scope(KubeContainer, user).alias(search_name=Lower("name"),search_image=Lower("image")).filter(
            Q(search_name__contains=q)|Q(search_image__contains=q))
        pods = pods.alias(search_name=Lower("name"),search_node=Lower("node"))
        term = Q(search_name__contains=q)|Q(search_node__contains=q)|Q(workload_id__in=ids(work))|Q(pk__in=ids(containers,"pod_id"))
        try:
            term |= Q(ip_address=str(ip_address(q)))
        except ValueError:
            pass
        pods = pods.filter(term)
    return ns, pods.select_related("namespace", "namespace__cluster").order_by("namespace__cluster__name","namespace__name","name","pk"), filters


def summary(user, namespaces, pods):
    result = pods.aggregate(total=Count("pk",distinct=True), **{
        key:Count("pk",filter=value[2],distinct=True) for key,value in HEALTH.items()
    })
    result["other"] = result["total"] - sum(result[k] for k in HEALTH)
    result["ready_pct"] = round(100*result["healthy"]/result["total"]) if result["total"] else 0
    containers = scope(KubeContainer,user).filter(pod_id__in=ids(pods))
    result["containers"] = containers.count()
    result["restarts"] = containers.aggregate(n=Sum("restart_count"))["n"] or 0
    result["workloads"] = scope(KubeWorkload,user).filter(namespace_id__in=ids(namespaces)).count()
    result["services"] = scope(KubeService,user).filter(namespace_id__in=ids(namespaces)).count()
    result["ingresses"] = scope(KubeIngress,user).filter(namespace_id__in=ids(namespaces)).count()
    result["policies"] = scope(KubeNetworkPolicy,user).filter(namespace_id__in=ids(namespaces)).count()
    result["namespaces"] = namespaces.count()
    result["clusters"] = scope(KubeCluster,user).filter(pk__in=ids(namespaces,"cluster_id")).count()
    return result


def page_url(filters, page=1, selected=None):
    params = {k:v for k,v in filters.items() if v}
    params["page"] = page
    if selected:
        params["pod"] = str(selected)
    return reverse("plugins:k8s_insights:dashboard")+"?"+urlencode(params)+("#k8s-selected" if selected else "")


def ns_rows(user, qs, pods, filters):
    # Namespace tile counts follow the pod filters; namespace records remain visible.
    stats = {r["namespace_id"]:r for r in pods.order_by().values("namespace_id").annotate(
        total=Count("pk",distinct=True),healthy=Count("pk",filter=HEALTH["healthy"][2],distinct=True))}
    policies = {r["namespace_id"]:r["n"] for r in scope(KubeNetworkPolicy,user).filter(namespace_id__in=ids(qs))
                .order_by().values("namespace_id").annotate(n=Count("pk"))}
    rows = []
    for ns in qs.select_related("cluster").order_by("cluster__name","name")[:20]:
        row = stats.get(ns.pk, {"total":0,"healthy":0})
        rows.append({"name":ns.name,"cluster":ns.cluster.name,"total":row["total"],"healthy":row["healthy"],
                     "not_ready":row["total"]-row["healthy"],"policies":policies.get(ns.pk,0),
                     "url":page_url({**filters,"cluster":str(ns.cluster_id),"namespace":str(ns.pk),"workload":""}),
                     "native":ns.get_absolute_url()})
    return rows


def workload_rows(user, namespaces, filters):
    workloads = list(scope(KubeWorkload,user).filter(namespace_id__in=ids(namespaces))
                     .select_related("namespace","namespace__cluster")
                     .order_by("namespace__cluster__name","namespace__name","name")[:32])
    stats = {r["workload_id"]:r for r in scope(KubePod,user).filter(workload_id__in=[w.pk for w in workloads])
             .order_by().values("workload_id").annotate(total=Count("pk"),ready=Count("pk",filter=HEALTH["healthy"][2]))}
    rows=[]
    for w in workloads:
        values=stats.get(w.pk,{"total":0,"ready":0})
        rows.append({"name":w.name,"kind":w.kind,"namespace":w.namespace.name,"cluster":w.namespace.cluster.name,
                     "desired":w.desired_replicas,"total":values["total"],"ready":values["ready"],
                     "not_ready":values["total"]-values["ready"],
                     "url":page_url({**filters,"cluster":str(w.namespace.cluster_id),"namespace":str(w.namespace_id),
                                     "workload":str(w.pk),"health":"","q":""}),"native":w.get_absolute_url()})
    return rows


def pod_rows(user, pods, filters, page, chosen):
    works = {w.pk:w for w in scope(KubeWorkload,user).filter(pk__in={p.workload_id for p in pods if p.workload_id})}
    counts = {r["pod_id"]:r for r in scope(KubeContainer,user).filter(pod_id__in=[p.pk for p in pods])
              .order_by().values("pod_id").annotate(total=Count("pk"),ready=Count("pk",filter=Q(ready=True)),
                                                  restarts=Sum("restart_count"))}
    policies=defaultdict(list)
    for p in scope(KubeNetworkPolicy,user).filter(namespace_id__in={pod.namespace_id for pod in pods}):
        policies[p.namespace_id].append(p)
    rows=[]
    for pod in pods:
        directions=[policy.types(p) for p in policies[pod.namespace_id] if policy.matches(p.pod_selector,pod.labels)]
        rows.append({"id":pod.pk,"name":pod.name,"cluster":pod.namespace.cluster.name,"namespace":pod.namespace.name,
                     "workload":link(works.get(pod.workload_id)),"health":status(pod),"phase":pod.phase,"reason":pod.reason,
                     "node":pod.node,"ip":pod.ip_address,"counts":counts.get(pod.pk,{"total":0,"ready":0,"restarts":0}),
                     "policy_in":sum("Ingress" in d for d in directions),"policy_out":sum("Egress" in d for d in directions),
                     "url":page_url(filters,page,pod.pk),"selected":pod.pk==chosen})
    return rows


def service_selects(service,pod):
    # A missing/empty Service selector doesn't select anything automatically.
    return bool(service.selector) and all(pod.labels.get(k)==v for k,v in service.selector.items())


def describe_ports(ports):
    return [f"{p.get('protocol','TCP')}/{p.get('port','?')} → {p.get('targetPort',p.get('port','?'))}" for p in ports]


def detail(user,pod):
    ns = pod.namespace
    work = scope(KubeWorkload,user).filter(pk=pod.workload_id).first() if pod.workload_id else None
    containers = list(scope(KubeContainer,user).filter(pod=pod).order_by("name")[:100])
    services = scope(KubeService,user).filter(namespace=ns)
    picked = {s.name:s for s in services if service_selects(s,pod)}
    ingress_rows=[]
    for ing in scope(KubeIngress,user).filter(namespace=ns):
        for route in ing.routes:
            if route.get("service") in picked:
                svc = picked[route["service"]]
                ingress_rows.append({"ingress":link(ing),"host":route.get("host"),"path":route.get("path"),
                                     "tls":ing.tls,"service":link(svc),"port":route.get("service_port")})
    policies = [p for p in scope(KubeNetworkPolicy,user).filter(namespace=ns).select_related("namespace")
                if policy.matches(p.pod_selector,pod.labels)]
    sampled = list(scope(KubePod,user).filter(namespace__cluster_id=ns.cluster_id)
                   .select_related("namespace").order_by("namespace__name","name","pk")[:1001]) if policies else []
    truncated = len(sampled)>1000
    sampled = sampled[:1000]
    directions={}
    for direction in ("Ingress","Egress"):
        selected = [p for p in policies if direction in policy.types(p)]
        directions[direction.lower()] = {
            "selected":len(selected),
            "policies":[{"object":link(p),"selector":policy.selectors_text(p.pod_selector),
                         "rules":policy.rule_cards(p,direction,sampled,truncated)} for p in selected],
        }
    # Workload health is scoped to visible pods; desired replicas are a configured value.
    workload_pods = scope(KubePod,user).filter(workload=work) if work else scope(KubePod,user).none()
    replicas = workload_pods.aggregate(total=Count("pk"),ready=Count("pk",filter=HEALTH["healthy"][2]))
    return {"name":pod.name,"id":pod.pk,"url":pod.get_absolute_url(),"namespace":ns.name,"cluster":ns.cluster.name,
            "health":status(pod),"phase":pod.phase,"reason":pod.reason,"labels":pod.labels,
            "node":pod.node,"ip":pod.ip_address,"updated":pod.last_updated,
            "workload":link(work),"kind":work.kind if work else None,"desired":work.desired_replicas if work else None,
            "replicas":replicas,"containers":containers,
            "services":[{**link(s),"ip":s.cluster_ip,"ports":describe_ports(s.ports)} for s in picked.values()],
            "routes":ingress_rows,"ingress":directions["ingress"],"egress":directions["egress"]}


def inventory_queryset(user, kind):
    item=MODELS.get(kind)
    if not item:
        return None
    model=item[1]
    qs=scope(model,user)
    if model is KubeNamespace:
        qs=qs.select_related("cluster")
    elif model is KubeContainer:
        qs=qs.select_related("pod__namespace__cluster")
    elif model is not KubeCluster:
        qs=qs.select_related("namespace__cluster")
    return qs.order_by("name","pk")


def inventory_context(obj):
    if isinstance(obj,KubeCluster):
        return obj.platform
    if isinstance(obj,KubeNamespace):
        return obj.cluster.name
    ns=obj.pod.namespace if isinstance(obj,KubeContainer) else obj.namespace
    return f"{ns.cluster.name} / {ns.name}" + (f" / {obj.pod.name}" if isinstance(obj,KubeContainer) else "")


def inventory_fields(user,obj):
    """Explicit fields only. Never serialize hidden foreign keys or secrets."""
    fields = {"Name":obj.name,"Record last modified":obj.last_updated}
    if isinstance(obj,KubeCluster):
        fields.update(Version=obj.version,Platform=obj.platform,Source=obj.source,Description=obj.description)
    elif isinstance(obj,KubeNamespace):
        fields.update(Labels=obj.labels,Cluster=obj.cluster.name)
    elif isinstance(obj,KubeWorkload):
        fields.update(Kind=obj.kind,Namespace=obj.namespace.name,Labels=obj.labels,Desired_replicas=obj.desired_replicas)
    elif isinstance(obj,KubePod):
        fields.update(Namespace=obj.namespace.name,Phase=obj.phase,Ready=obj.ready,Reason=obj.reason,
                      IP=obj.ip_address,Node=obj.node,Labels=obj.labels)
        w=scope(KubeWorkload,user).filter(pk=obj.workload_id).first()
        if w:fields["Workload"]=w.name
    elif isinstance(obj,KubeContainer):
        fields.update(Pod=obj.pod.name,Image=obj.image,State=obj.state,Ready=obj.ready,
                      Restart_count=obj.restart_count,Reason=obj.reason,Ports=obj.ports)
    elif isinstance(obj,KubeService):
        fields.update(Namespace=obj.namespace.name,Type=obj.service_type,Cluster_IP=obj.cluster_ip,
                      Selector=obj.selector,Ports=obj.ports)
    elif isinstance(obj,KubeIngress):
        # Backend names are declarations on the visible Ingress object.
        fields.update(Namespace=obj.namespace.name,Class=obj.ingress_class,TLS=obj.tls,Routes=obj.routes)
    elif isinstance(obj,KubeNetworkPolicy):
        fields.update(Namespace=obj.namespace.name,Pod_selector=obj.pod_selector,Policy_types=policy.types(obj),
                      Ingress=obj.ingress,Egress=obj.egress)
    return fields
