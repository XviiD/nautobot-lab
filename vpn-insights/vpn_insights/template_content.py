from nautobot.apps.ui import DistinctViewTab, TemplateExtension


class TunnelInsightsTab(TemplateExtension):
    model = "vpn.vpntunnel"
    object_detail_tabs = (
        DistinctViewTab(weight=150, tab_id="vpn_insights_visual", label="Visual Overview",
                        url_name="plugins:vpn_insights:visual", required_permissions=["vpn.view_vpntunnel"]),
    )


template_extensions = [TunnelInsightsTab]
