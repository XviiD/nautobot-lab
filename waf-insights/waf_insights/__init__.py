from nautobot.apps import NautobotAppConfig


class WafInsightsConfig(NautobotAppConfig):
    name = "waf_insights"
    verbose_name = "WAF Insights"
    description = "Vendor-neutral web application firewall inventory and declared traffic topology."
    version = "0.1.0"
    base_url = "waf-insights"
    min_version = "3.1.0"
    max_version = "3.99.99"
    home_view_name = "plugins:waf_insights:dashboard"


config = WafInsightsConfig
