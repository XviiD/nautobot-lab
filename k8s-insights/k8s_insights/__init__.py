from nautobot.apps import NautobotAppConfig


class KubernetesInsightsConfig(NautobotAppConfig):
    name = "k8s_insights"
    verbose_name = "Kubernetes Insights"
    description = "Kubernetes inventory, recorded health and network policy visualization."
    version = "0.1.0"
    base_url = "k8s-insights"
    min_version = "3.1.0"
    max_version = "3.99.99"
    home_view_name = "plugins:k8s_insights:dashboard"


config = KubernetesInsightsConfig
