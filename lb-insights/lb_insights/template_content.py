from nautobot.apps.ui import DistinctViewTab, TemplateExtension


class VirtualServerInsightsTab(TemplateExtension):
    model = "load_balancers.virtualserver"
    object_detail_tabs = (
        DistinctViewTab(
            weight=150,
            tab_id="lb_insights_visual",
            label="Visual Overview",
            url_name="plugins:lb_insights:visual",
            required_permissions=["load_balancers.view_virtualserver"],
        ),
    )


template_extensions = [VirtualServerInsightsTab]
