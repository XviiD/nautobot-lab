"""Normalized, cluster-scoped Kubernetes inventory. No cluster API calls."""
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from nautobot.apps.models import BaseModel

from .policy import validate_rules, validate_selector


class InventoryModel(BaseModel):
    name = models.CharField(max_length=253)
    created = models.DateTimeField(auto_now_add=True)
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ["name"]

    def __str__(self):
        return self.name

    def get_absolute_url(self, api=False):
        # All inventory objects have a corresponding read-only inventory page.
        return reverse("plugins:k8s_insights:inventory_object", kwargs={
            "kind": self._meta.model_name, "pk": self.pk,
        })


class KubeCluster(InventoryModel):
    name = models.CharField(max_length=253, unique=True)
    version = models.CharField(max_length=64, blank=True)
    platform = models.CharField(max_length=64, blank=True)
    source = models.CharField(max_length=64, default="manual")
    description = models.TextField(blank=True)
    natural_key_field_names = ["name"]


class KubeNamespace(InventoryModel):
    cluster = models.ForeignKey(KubeCluster, on_delete=models.CASCADE, related_name="namespaces")
    labels = models.JSONField(default=dict, blank=True)
    natural_key_field_names = ["cluster", "name"]

    class Meta(InventoryModel.Meta):
        unique_together = [("cluster", "name")]


class KubeWorkload(InventoryModel):
    namespace = models.ForeignKey(KubeNamespace, on_delete=models.CASCADE, related_name="workloads")
    kind = models.CharField(max_length=32, default="Deployment")
    desired_replicas = models.PositiveIntegerField(default=1)
    labels = models.JSONField(default=dict, blank=True)
    natural_key_field_names = ["namespace", "kind", "name"]

    class Meta(InventoryModel.Meta):
        unique_together = [("namespace", "kind", "name")]


class KubePod(InventoryModel):
    namespace = models.ForeignKey(KubeNamespace, on_delete=models.CASCADE, related_name="pods")
    workload = models.ForeignKey(KubeWorkload, on_delete=models.SET_NULL, related_name="pods", null=True, blank=True)
    labels = models.JSONField(default=dict, blank=True)
    node = models.CharField(max_length=253, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    phase = models.CharField(max_length=32, default="Pending")
    ready = models.BooleanField(default=False)
    reason = models.CharField(max_length=253, blank=True)
    natural_key_field_names = ["namespace", "name"]

    class Meta(InventoryModel.Meta):
        unique_together = [("namespace", "name")]

    def clean(self):
        super().clean()
        if self.workload_id and self.workload.namespace_id != self.namespace_id:
            raise ValidationError({"workload": "Workload must belong to the pod namespace."})


class KubeContainer(InventoryModel):
    pod = models.ForeignKey(KubePod, on_delete=models.CASCADE, related_name="containers")
    image = models.CharField(max_length=512)
    state = models.CharField(max_length=32, default="Waiting")
    ready = models.BooleanField(default=False)
    restart_count = models.PositiveIntegerField(default=0)
    reason = models.CharField(max_length=253, blank=True)
    ports = models.JSONField(default=list, blank=True)
    natural_key_field_names = ["pod", "name"]

    class Meta(InventoryModel.Meta):
        unique_together = [("pod", "name")]


class KubeService(InventoryModel):
    namespace = models.ForeignKey(KubeNamespace, on_delete=models.CASCADE, related_name="services")
    service_type = models.CharField(max_length=32, default="ClusterIP")
    cluster_ip = models.GenericIPAddressField(null=True, blank=True)
    selector = models.JSONField(default=dict, blank=True)
    ports = models.JSONField(default=list, blank=True)
    natural_key_field_names = ["namespace", "name"]

    class Meta(InventoryModel.Meta):
        unique_together = [("namespace", "name")]


class KubeIngress(InventoryModel):
    namespace = models.ForeignKey(KubeNamespace, on_delete=models.CASCADE, related_name="ingresses")
    ingress_class = models.CharField(max_length=64, blank=True)
    tls = models.BooleanField(default=False)
    # Each entry: host, path, service, service_port. Backend is same-namespace.
    routes = models.JSONField(default=list, blank=True)
    natural_key_field_names = ["namespace", "name"]

    class Meta(InventoryModel.Meta):
        unique_together = [("namespace", "name")]


class KubeNetworkPolicy(InventoryModel):
    namespace = models.ForeignKey(KubeNamespace, on_delete=models.CASCADE, related_name="network_policies")
    # Kubernetes-shaped selectors and ingress/egress lists, no serialized credentials.
    pod_selector = models.JSONField(default=dict, blank=True)
    policy_types = models.JSONField(default=list, blank=True)
    ingress = models.JSONField(default=list, blank=True)
    egress = models.JSONField(default=list, blank=True)
    natural_key_field_names = ["namespace", "name"]

    class Meta(InventoryModel.Meta):
        unique_together = [("namespace", "name")]

    def clean(self):
        super().clean()
        try:
            validate_selector(self.pod_selector)
            if not isinstance(self.policy_types,list) or set(self.policy_types) - {"Ingress", "Egress"}:
                raise ValueError("Invalid policy type.")
            validate_rules(self.ingress, "from")
            validate_rules(self.egress, "to")
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            raise ValidationError(str(exc)) from exc
