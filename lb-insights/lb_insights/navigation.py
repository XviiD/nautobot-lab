from nautobot.apps.ui import NavMenuGroup, NavMenuItem, NavMenuTab
from nautobot.core.ui.choices import NavigationIconChoices, NavigationWeightChoices

menu_items = (
    NavMenuTab(
        name="Load Balancers",
        icon=NavigationIconChoices.LOAD_BALANCERS,
        weight=NavigationWeightChoices.LOAD_BALANCERS,
        groups=(
            NavMenuGroup(name="Load Balancers", weight=100, items=(
                NavMenuItem(
                    name="Insights Dashboard",
                    link="plugins:lb_insights:dashboard",
                    weight=50,
                    permissions=["load_balancers.view_virtualserver"],
                ),
            )),
        ),
    ),
)
