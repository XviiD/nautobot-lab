from nautobot.apps import NautobotAppConfig


class VPNInsightsConfig(NautobotAppConfig):
    name = "vpn_insights"
    verbose_name = "VPN Insights"
    description = "Read-only visual overview of native VPN tunnel inventory."
    version = "0.1.0"
    base_url = "vpn-insights"
    min_version = "3.1.0"
    max_version = "3.99.99"
    home_view_name = "plugins:vpn_insights:dashboard"


config = VPNInsightsConfig
