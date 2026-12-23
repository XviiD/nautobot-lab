from nautobot.apps import NautobotAppConfig


class LBInsightsConfig(NautobotAppConfig):
    name = "lb_insights"
    verbose_name = "Load Balancer Insights"
    description = "Read-only visual overview of native load balancer inventory."
    version = "0.1.1"
    base_url = "lb-insights"
    min_version = "3.1.0"
    max_version = "3.99.99"
    home_view_name = "plugins:lb_insights:dashboard"


config = LBInsightsConfig
