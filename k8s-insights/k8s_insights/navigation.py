from nautobot.apps.ui import NavMenuGroup, NavMenuItem, NavMenuTab
from nautobot.core.ui.choices import NavigationIconChoices, NavigationWeightChoices

menu_items = (
    NavMenuTab(name="Kubernetes", icon=NavigationIconChoices.CLOUD, weight=925,
               groups=(NavMenuGroup(name="Kubernetes Insights", weight=100, items=(
                   NavMenuItem(name="Insights Dashboard", link="plugins:k8s_insights:dashboard", weight=10,
                               permissions=["k8s_insights.view_kubecluster", "k8s_insights.view_kubepod"]),
                   NavMenuItem(name="Inventory", link="plugins:k8s_insights:inventory", weight=20,
                               permissions=["k8s_insights.view_kubecluster"]),
               )),)),
)
