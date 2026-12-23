"""Permission-scoped topology. Missing or hidden references are never inferred."""
from django.apps import apps
from django.urls import reverse
from django.utils.http import urlencode
from nautobot.load_balancers.models import VirtualServer

from .models import WafGateway,WafInstance,WafPolicy,WafEndpoint,WafRoute


def visible(model,user):
    return model.objects.restrict(user,"view")


def ids(qs):
    return qs.order_by().values("pk")


def scope(model,user):
    qs=visible(model,user)
    if model in (WafInstance,WafEndpoint):
        return qs.filter(gateway_id__in=ids(visible(WafGateway,user)))
    if model is WafRoute:
        return qs.filter(endpoint_id__in=ids(scope(WafEndpoint,user)))
    return qs


def endpoint_url(endpoint):
    return reverse("plugins:waf_insights:dashboard")+"?"+urlencode({"endpoint":str(endpoint.pk)})


def unique(qs):
    rows=list(qs[:2])
    return rows[0] if len(rows)==1 else None


def policy_for(endpoint,user):
    return scope(WafPolicy,user).filter(pk=endpoint.policy_id).first() if endpoint.policy_id else None


def protection(endpoint,policy):
    if not endpoint.enabled:
        return "disabled"
    if not policy:
        return "unknown"
    return policy.mode


def lb_for(endpoint,user):
    if not endpoint.lb_virtual_server or not user.has_perm("load_balancers.view_virtualserver"):
        return None
    # Tenant must itself be visible. Never inspect a hidden LB object.
    from nautobot.tenancy.models import Tenant
    tenants=Tenant.objects.restrict(user,"view").filter(name=endpoint.lb_tenant)
    return unique(visible(VirtualServer,user).filter(name=endpoint.lb_virtual_server,tenant_id__in=ids(tenants)))


def k8s_available():
    return apps.is_installed("k8s_insights")


def k8s_route(route,user):
    if not route.cluster or not k8s_available():
        return None
    from k8s_insights.models import KubeIngress,KubeService,KubePod
    from k8s_insights.services import scope as ks
    ingress=unique(ks(KubeIngress,user).filter(namespace__cluster__name=route.cluster,
                                               namespace__name=route.namespace,name=route.ingress))
    if not ingress:
        return None
    expected=(route.ingress_host,route.ingress_path,route.service,route.service_port)
    if not any((r.get("host"),r.get("path"),r.get("service"),r.get("service_port"))==expected for r in ingress.routes):
        return None
    service=unique(ks(KubeService,user).filter(namespace_id=ingress.namespace_id,name=route.service))
    if service and not any(port.get("port")==route.service_port for port in service.ports):
        service=None
    pods=[]
    if service and service.selector:
        # Selector-based candidates, not EndpointSlice or observed traffic.
        for pod in ks(KubePod,user).filter(namespace_id=ingress.namespace_id).iterator():
            if all(pod.labels.get(k)==v for k,v in service.selector.items()):
                pods.append(pod)
    return {"ingress":ingress,"service":service,"pods":pods[:12],
            "total":len(pods),"ready":sum(p.ready and p.phase=="Running" for p in pods)}


def detail(endpoint,user):
    policy=policy_for(endpoint,user)
    return {"endpoint":endpoint,"policy":policy,"mode":protection(endpoint,policy),
            "lb":lb_for(endpoint,user),
            "routes":[{"route":r,"k8s":k8s_route(r,user)} for r in scope(WafRoute,user).filter(endpoint=endpoint)],
            "instances":scope(WafInstance,user).filter(gateway=endpoint.gateway)}


def links_for_lb(instance,user):
    if not user.has_perm("waf_insights.view_wafendpoint") or lb_tenant_name(instance,user) is None:
        return []
    qs=scope(WafEndpoint,user).filter(lb_virtual_server=instance.name,lb_tenant=lb_tenant_name(instance,user))
    return [{"name":ep.hostname,"url":endpoint_url(ep)} for ep in qs if (lb:=lb_for(ep,user)) and lb.pk==instance.pk]


def lb_tenant_name(instance,user):
    from nautobot.tenancy.models import Tenant
    return Tenant.objects.restrict(user,"view").filter(pk=instance.tenant_id).values_list("name",flat=True).first()


def links_for_ingress(ingress,user):
    if not user.has_perm("waf_insights.view_wafendpoint") or not k8s_available():
        return []
    from k8s_insights.models import KubeIngress
    from k8s_insights.services import scope as ks
    if not ks(KubeIngress,user).filter(pk=ingress.pk).exists():
        return []
    ns=ingress.namespace
    qs=scope(WafRoute,user).filter(cluster=ns.cluster.name,namespace=ns.name,ingress=ingress.name).select_related("endpoint")
    links={}
    for route in qs:
        resolved=k8s_route(route,user)
        if resolved and resolved["ingress"].pk==ingress.pk:
            links[route.endpoint_id]={"name":route.endpoint.hostname,"url":endpoint_url(route.endpoint)}
    return list(links.values())


def coverage(user):
    """Only explicit declarations per visible ingress route; no claim of actual security."""
    if not k8s_available():
        return []
    from k8s_insights.models import KubeIngress
    from k8s_insights.services import scope as ks
    mappings={}
    policies={p.pk:p for p in scope(WafPolicy,user)}
    for r in scope(WafRoute,user).select_related("endpoint"):
        ep=r.endpoint
        key=(r.cluster,r.namespace,r.ingress,r.ingress_host,r.ingress_path,r.service,r.service_port)
        mappings.setdefault(key,set()).add(protection(ep,policies.get(ep.policy_id)))
    rows=[]
    for ing in ks(KubeIngress,user).select_related("namespace__cluster")[:100]:
        ns=ing.namespace
        for route in ing.routes:
            key=(ns.cluster.name,ns.name,ing.name,route.get("host"),route.get("path"),route.get("service"),route.get("service_port"))
            modes=mappings.get(key,set())
            state=declared_state(modes)
            rows.append({"cluster":ns.cluster.name,"namespace":ns.name,"host":route.get("host"),
                         "path":route.get("path"),"state":state,"url":ing.get_absolute_url()})
    return rows


def declared_state(modes):
    modes=set(modes)
    return ("Mixed declarations: "+", ".join(sorted(modes)) if len(modes)>1 else
            "Blocking declared" if modes=={"blocking"} else "Detection only" if modes=={"detection"} else
            "Disabled declared" if modes=={"disabled"} else "Unknown / no visible blocking mapping")


def lb_coverage(user):
    """Visible HTTP/S virtual servers; missing mappings are unknown, not unprotected."""
    if not user.has_perm("load_balancers.view_virtualserver"):
        return []
    from django.db.models.functions import Lower
    from nautobot.tenancy.models import Tenant
    tenants={t.pk:t.name for t in Tenant.objects.restrict(user,"view")}
    policies={p.pk:p for p in scope(WafPolicy,user)}
    mappings={}
    for ep in scope(WafEndpoint,user).exclude(lb_virtual_server=""):
        key=(ep.lb_tenant,ep.lb_virtual_server)
        mappings.setdefault(key,set()).add(protection(ep,policies.get(ep.policy_id)))
    rows=[]
    for vs in visible(VirtualServer,user).alias(protocol_lc=Lower("protocol")).filter(protocol_lc__in=["http","https"]).order_by("name","pk")[:100]:
        name=tenants.get(vs.tenant_id)
        modes=mappings.get((name,vs.name),set()) if name else set()
        rows.append({"name":vs.name,"url":vs.get_absolute_url(),"enabled":vs.enabled,"state":declared_state(modes)})
    return rows
