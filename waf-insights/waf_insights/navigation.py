from nautobot.apps.ui import NavMenuGroup, NavMenuItem, NavMenuTab
from nautobot.core.ui.choices import NavigationIconChoices

menu_items = (
    NavMenuTab(name="WAF", icon=NavigationIconChoices.CLOUD, weight=930,
               groups=(NavMenuGroup(name="WAF Insights", weight=100, items=(
                   NavMenuItem(name="Insights Dashboard", link="plugins:waf_insights:dashboard", weight=10,
                               permissions=["waf_insights.view_wafgateway","waf_insights.view_wafendpoint"]),
               )),)),
)
