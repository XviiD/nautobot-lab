import json
from django.apps import apps

from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models.functions import Lower
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.http import require_safe

from . import services
from .models import KubeCluster, KubeNamespace, KubePod, KubeWorkload, KubeIngress


@login_required
@permission_required(("k8s_insights.view_kubecluster","k8s_insights.view_kubepod"),raise_exception=True)
@require_safe
def dashboard(request):
    ns,pods,filters=services.filters_and_pods(request.user,request.GET)
    page=Paginator(pods,services.PAGE_SIZE).get_page(request.GET.get("page"))
    items=list(page.object_list)
    chosen=services.uuid_or_none(request.GET.get("pod"))
    selected=next((x for x in items if x.pk==chosen),items[0] if items else None)
    all_ns=services.scope(KubeNamespace,request.user)
    if filters["cluster"]:
        pk=services.uuid_or_none(filters["cluster"])
        all_ns=all_ns.filter(cluster_id=pk) if pk else all_ns.none()
    return render(request,"k8s_insights/dashboard.html",{
        "title":"Kubernetes Insights","filters":filters,"page":page,
        "clusters":services.scope(KubeCluster,request.user).order_by("name"),
        "namespaces":all_ns.select_related("cluster").order_by("cluster__name","name"),
        "summary":services.summary(request.user,ns,pods),
        "ns_rows":services.ns_rows(request.user,ns,pods,filters),
        "workload_rows":services.workload_rows(request.user,ns,filters),
        "workloads":services.scope(KubeWorkload,request.user).filter(namespace_id__in=services.ids(ns))
                    .select_related("namespace","namespace__cluster").order_by("namespace__cluster__name","namespace__name","name")[:250],
        "rows":services.pod_rows(request.user,items,filters,page.number,selected.pk if selected else None),
        "detail":services.detail(request.user,selected) if selected else None,
        "prev_url":services.page_url(filters,page.previous_page_number()) if page.has_previous() else None,
        "next_url":services.page_url(filters,page.next_page_number()) if page.has_next() else None,
    })


@login_required
@permission_required("k8s_insights.view_kubecluster",raise_exception=True)
@require_safe
def inventory(request):
    kind=request.GET.get("kind","kubecluster")
    qs=services.inventory_queryset(request.user,kind)
    if qs is None:
        raise Http404
    q=(request.GET.get("q") or "")[:120]
    if q:
        qs=qs.alias(search_name=Lower("name")).filter(search_name__contains=q.lower())
    page=Paginator(qs,50).get_page(request.GET.get("page"))
    rows=[{"name":obj.name,"url":obj.get_absolute_url(),"context":services.inventory_context(obj)} for obj in page]
    tabs=[{"kind":key,"name":name} for key,(name,model) in services.MODELS.items()
          if request.user.has_perm(f"k8s_insights.view_{model._meta.model_name}")]
    def page_url(n):
        return reverse("plugins:k8s_insights:inventory")+"?"+urlencode({"kind":kind,"q":q,"page":n})
    return render(request,"k8s_insights/inventory.html",{
        "title":"Kubernetes Inventory","kind":kind,"q":q,"tabs":tabs,"page":page,"rows":rows,
        "prev_url":page_url(page.previous_page_number()) if page.has_previous() else None,
        "next_url":page_url(page.next_page_number()) if page.has_next() else None})


@login_required
@permission_required("k8s_insights.view_kubecluster",raise_exception=True)
@require_safe
def inventory_object(request,kind,pk):
    qs=services.inventory_queryset(request.user,kind)
    if qs is None:
        raise Http404
    obj=get_object_or_404(qs,pk=pk)
    fields=services.inventory_fields(request.user,obj)
    values=[(k.replace("_"," "),json.dumps(v,indent=2,ensure_ascii=False) if isinstance(v,(dict,list)) else v)
            for k,v in fields.items()]
    waf_links=[]
    if isinstance(obj,KubeIngress) and apps.is_installed("waf_insights"):
        from waf_insights.services import links_for_ingress
        waf_links=links_for_ingress(obj,request.user)
    return render(request,"k8s_insights/object.html",{
        "waf_links":waf_links,
        "title":obj.name,"object":obj,"kind":kind,"values":values,
        "pod_detail":services.detail(request.user,obj) if isinstance(obj,KubePod) else None})
