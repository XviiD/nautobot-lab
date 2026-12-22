from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.views.decorators.http import require_safe
from nautobot.apps.utils import get_detail_view_components_context_for_model
from nautobot.apps.views import ObjectView
from nautobot.vpn.models import VPNTunnel
from . import services


@login_required
@permission_required("vpn.view_vpntunnel", raise_exception=True)
@require_safe
def dashboard(request):
    tunnels, filters = services.filter_tunnels(request.user, request.GET)
    page = Paginator(tunnels, services.PAGE_SIZE).get_page(request.GET.get("page"))
    items = list(page.object_list)
    chosen = services.uuid_or_none(request.GET.get("tunnel"))
    selected = next((item for item in items if item.pk == chosen), items[0] if items else None)
    rows = services.tunnel_rows(request.user, items, filters, page.number, selected.pk if selected else None)
    return render(request, "vpn_insights/dashboard.html", {
        "title": "VPN Insights", "summary": services.summary(request.user, tunnels),
        "filters": filters, "options": services.options(request.user), "rows": rows,
        "graph": services.topology(rows), "page": page,
        "detail": services.detail(request.user, selected) if selected else None,
        "previous_url": services.url(filters, page.previous_page_number()) if page.has_previous() else None,
        "next_url": services.url(filters, page.next_page_number()) if page.has_next() else None,
    })


class TunnelVisualView(ObjectView):
    queryset = VPNTunnel.objects.all()
    template_name = "vpn_insights/visual.html"

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)
        context.update(get_detail_view_components_context_for_model(VPNTunnel))
        context["active_tab"] = "vpn_insights_visual"
        context["detail"] = services.detail(request.user, instance)
        return context
