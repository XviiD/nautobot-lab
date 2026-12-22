from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.views.decorators.http import require_safe
from nautobot.apps.utils import get_detail_view_components_context_for_model
from nautobot.apps.views import ObjectView
from nautobot.load_balancers.models import VirtualServer

from . import services


@login_required
@permission_required("load_balancers.view_virtualserver", raise_exception=True)
@require_safe
def dashboard(request):
    servers, filters = services.filter_servers(request.user, request.GET)
    page = Paginator(servers, services.PAGE_SIZE).get_page(request.GET.get("page"))
    page_servers = list(page.object_list)
    selected_pk = services.uuid_or_none(request.GET.get("vs"))
    # Select only an object on the visible page. Filtering/paging resets a
    # selection that no longer belongs to the result set.
    selected = next((s for s in page_servers if s.pk == selected_pk), None)
    if selected is None and page_servers:
        selected = page_servers[0]
    return render(request, "lb_insights/dashboard.html", {
        "title": "Load Balancer Insights",
        "filters": filters, "options": services.filter_options(request.user),
        "summary": services.fleet_summary(request.user, servers),
        "rows": services.server_rows(request.user, page_servers, filters, page.number, selected.pk if selected else None),
        "detail": services.server_detail(request.user, selected) if selected else None,
        "page": page, "page_size": services.PAGE_SIZE,
        "previous_url": services.url_with_params(filters, page=page.previous_page_number()) if page.has_previous() else None,
        "next_url": services.url_with_params(filters, page=page.next_page_number()) if page.has_next() else None,
    })


class VirtualServerVisualView(ObjectView):
    """Native detail tab. ObjectView enforces the base object's view permission."""
    queryset = VirtualServer.objects.all()
    template_name = "lb_insights/visual.html"

    def get_extra_context(self, request, instance):
        context = super().get_extra_context(request, instance)
        context.update(get_detail_view_components_context_for_model(VirtualServer))
        context["active_tab"] = "lb_insights_visual"
        context["detail"] = services.server_detail(request.user, instance)
        return context
