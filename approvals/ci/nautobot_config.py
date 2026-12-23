"""Isolated configuration for CI only, not for a deployed Nautobot."""
import os

from nautobot.core.settings import *  # noqa: F403

SECRET_KEY = "local-ci-only-not-for-production-61d0bff8eae8cf00a1"
ALLOWED_HOSTS = ["testserver", "localhost"]
INSTALLATION_METRICS_ENABLED = False
PLUGINS = ["nautobot_firewall_models", "destination_approvals", "lb_insights", "vpn_insights", "k8s_insights", "waf_insights"]
PLUGINS_CONFIG = {
    "destination_approvals": {
        "team_groups": {"linux-team": "Linux Approvers", "dba-team": "DBA Approvers",
                        "windows-team": "Windows Approvers", "network-team": "Network Approvers"},
        "risk_groups": {"medium": "Network Approvers", "high": "Security Approvers"},
    },
}

# Only local, disposable CI databases are allowed. Django will create and drop
# test_nautobot_ci. Never point this configuration at a real Nautobot.
engine = os.environ.get("CI_DB_ENGINE", "postgresql")
if engine not in ("postgresql", "mysql"):
    raise RuntimeError("CI_DB_ENGINE must be postgresql or mysql")
DATABASES = {
    "default": {
        "ENGINE": f"django.db.backends.{engine}",
        "HOST": "127.0.0.1",
        "PORT": os.environ.get("CI_DB_PORT", "5432" if engine == "postgresql" else "3306"),
        "NAME": "nautobot_ci",
        "USER": os.environ.get("CI_DB_USER", "ci" if engine == "postgresql" else "root"),
        "PASSWORD": os.environ.get("CI_DB_PASSWORD", "nautobot-ci-only"),
        "CONN_MAX_AGE": 0,
        "TEST": {"NAME": "test_nautobot_ci"},
    },
}
if engine == "mysql":
    DATABASES["default"]["OPTIONS"] = {"charset": "utf8mb4"}
    DATABASES["default"]["TEST"].update(
        {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_0900_as_cs"}
    )

CONSTANCE_BACKEND = "constance.backends.memory.MemoryBackend"
TEST_USE_FACTORIES = False
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_STORE_EAGER_RESULT = True
CELERY_BROKER_URL = "memory://"
CONTENT_TYPE_CACHE_TIMEOUT = 0
