from nautobot.apps.ui import NavMenuGroup, NavMenuItem, NavMenuTab
from nautobot.core.ui.choices import NavigationIconChoices, NavigationWeightChoices

menu_items = (
    NavMenuTab(name="VPN", icon=NavigationIconChoices.VPN, weight=NavigationWeightChoices.VPN,
               groups=(NavMenuGroup(name="VPNs", weight=100, items=(
                   NavMenuItem(name="Insights Dashboard", link="plugins:vpn_insights:dashboard", weight=50,
                               permissions=["vpn.view_vpntunnel"]),
               )),)),
)
