from collections import Counter
from datetime import timedelta
from uuid import UUID

from django.contrib.auth.decorators import login_required,permission_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.db.models.functions import Lower
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.http import require_safe

from . import services as svc
from .models import WafEndpoint,WafGateway,WafPolicy,WafInstance


@login_required
@permission_required(("waf_insights.view_wafgateway","waf_insights.view_wafendpoint"),raise_exception=True)
@require_safe
def dashboard(request):
    gateways=svc.scope(WafGateway,request.user)
    endpoints=svc.scope(WafEndpoint,request.user).select_related("gateway")
    filters={key:(request.GET.get(key) or "")[:120] for key in ("q","gateway","mode","exposure")}
    if filters["gateway"]:
        try:
            gateway_id=UUID(filters["gateway"])
            endpoints=endpoints.filter(gateway_id=gateway_id)
        except ValueError:
            endpoints=endpoints.none()
    if filters["q"]:
        endpoints=endpoints.alias(host_lower=Lower("hostname"),name_lower=Lower("name")).filter(
            Q(host_lower__contains=filters["q"].lower())|Q(name_lower__contains=filters["q"].lower()))
    if filters["exposure"] in ("public","internal"):
        endpoints=endpoints.filter(exposure=filters["exposure"])
    policies={p.pk:p for p in svc.scope(WafPolicy,request.user)}
    if filters["mode"]=="disabled":
        endpoints=endpoints.filter(Q(enabled=False)|Q(policy_id__in=[pk for pk,p in policies.items() if p.mode=="disabled"]))
    elif filters["mode"] in ("blocking","detection"):
        endpoints=endpoints.filter(enabled=True,policy_id__in=[pk for pk,p in policies.items() if p.mode==filters["mode"]])
    elif filters["mode"]=="unknown":
        endpoints=endpoints.filter(enabled=True).exclude(policy_id__in=[pk for pk,p in policies.items() if p.mode!="unknown"])
    counts=Counter(svc.protection(ep,policies.get(ep.policy_id)) for ep in endpoints.iterator())
    page=Paginator(endpoints.order_by("hostname","gateway__name","pk"),25).get_page(request.GET.get("page"))
    items=list(page)
    # A direct cross-app link may select an endpoint outside the default first page.
    selected=None
    try:
        selected=endpoints.filter(pk=UUID(request.GET.get("endpoint",""))).first()
    except ValueError:
        pass
    selected=selected or (items[0] if items else None)
    def url(**params):
        return reverse("plugins:waf_insights:dashboard")+"?"+urlencode({**filters,**params})
    today=timezone.localdate()
    rows=[]
    for ep in items:
        policy=policies.get(ep.policy_id)
        rows.append({"ep":ep,"policy":policy,"mode":svc.protection(ep,policy),
                     "days":(ep.cert_expires-today).days if ep.cert_expires else None,
                     "url":url(endpoint=ep.pk,page=page.number)})
    instances=svc.scope(WafInstance,request.user)
    summary={"total":sum(counts.values()),"blocking":counts["blocking"],"detection":counts["detection"],
             "disabled":counts["disabled"],"unknown":counts["unknown"],"gateways":gateways.count(),
             "instances":instances.count(),"healthy":instances.filter(health="healthy").count(),
             "drift":endpoints.filter(config_state="drift").count(),
             "cert_risk":endpoints.filter(tls=True,cert_expires__lte=today+timedelta(days=30)).count()}
    return render(request,"waf_insights/dashboard.html",{"title":"WAF Insights","filters":filters,"gateways":gateways,
        "gateway_rows":[{"gateway":g,"instances":instances.filter(gateway=g),"url":url(gateway=g.pk)} for g in gateways[:50]],
        "summary":summary,"rows":rows,"page":page,
        "prev_url":url(page=page.previous_page_number()) if page.has_previous() else None,
        "next_url":url(page=page.next_page_number()) if page.has_next() else None,
        "detail":svc.detail(selected,request.user) if selected else None,
        "coverage":svc.coverage(request.user),"lb_coverage":svc.lb_coverage(request.user),"k8s_available":svc.k8s_available()})
