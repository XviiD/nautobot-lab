"""Recorded WAF configuration and explicit application routing references."""
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.urls import reverse
from nautobot.apps.models import BaseModel


class InventoryModel(BaseModel):
    name = models.CharField(max_length=253)
    created = models.DateTimeField(auto_now_add=True)
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ["name"]

    def __str__(self):
        return self.name


class WafGateway(InventoryModel):
    name = models.CharField(max_length=253, unique=True)
    vendor = models.CharField(max_length=64, default="BunkerWeb")
    version = models.CharField(max_length=64)
    deployment = models.CharField(max_length=64)
    environment = models.CharField(max_length=64)
    health = models.CharField(max_length=16, choices=[(x,x.title()) for x in ("healthy","degraded","down","unknown")])
    source = models.CharField(max_length=64, default="manual")
    observed_at = models.DateTimeField(null=True, blank=True)
    natural_key_field_names = ["name"]


class WafInstance(InventoryModel):
    gateway = models.ForeignKey(WafGateway, on_delete=models.CASCADE, related_name="instances")
    address = models.GenericIPAddressField(null=True, blank=True)
    health = models.CharField(max_length=16, choices=[(x,x.title()) for x in ("healthy","degraded","down","unknown")])
    version = models.CharField(max_length=64)
    natural_key_field_names = ["gateway","name"]

    class Meta(InventoryModel.Meta):
        unique_together = [("gateway","name")]


class WafPolicy(InventoryModel):
    name = models.CharField(max_length=253, unique=True)
    engine = models.CharField(max_length=64)
    crs_version = models.CharField(max_length=64, blank=True)
    mode = models.CharField(max_length=16, choices=[("blocking","Blocking"),("detection","Detection only"),("disabled","Disabled"),("unknown","Unknown")])
    paranoia_level = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1),MaxValueValidator(4)])
    rate_limit_rpm = models.PositiveIntegerField(null=True, blank=True)
    bot_protection = models.BooleanField(default=False)
    exceptions = models.JSONField(default=list, blank=True)
    source = models.CharField(max_length=64, default="manual")
    natural_key_field_names = ["name"]


class WafEndpoint(InventoryModel):
    gateway = models.ForeignKey(WafGateway, on_delete=models.CASCADE, related_name="endpoints")
    policy = models.ForeignKey(WafPolicy, on_delete=models.SET_NULL, null=True, blank=True, related_name="endpoints")
    hostname = models.CharField(max_length=253)
    enabled = models.BooleanField(default=True)
    exposure = models.CharField(max_length=16, choices=[("public","Public"),("internal","Internal")])
    tls = models.BooleanField(default=True)
    cert_issuer = models.CharField(max_length=253, blank=True)
    cert_expires = models.DateField(null=True, blank=True)
    config_state = models.CharField(max_length=16, choices=[(x,x.title()) for x in ("in-sync","drift","unknown")])
    # Explicit reference; no dependency on another optional app or name-only global matches.
    lb_tenant = models.CharField(max_length=253, blank=True)
    lb_virtual_server = models.CharField(max_length=253, blank=True)
    natural_key_field_names = ["gateway","hostname"]

    class Meta(InventoryModel.Meta):
        unique_together = [("gateway","hostname")]

    def clean(self):
        super().clean()
        if bool(self.lb_tenant) != bool(self.lb_virtual_server):
            raise ValidationError("LB reference requires both tenant and virtual server.")


class WafRoute(InventoryModel):
    endpoint = models.ForeignKey(WafEndpoint, on_delete=models.CASCADE, related_name="routes")
    path = models.CharField(max_length=253)
    upstream = models.CharField(max_length=253)
    # Optional explicit reference to the exact host/path/backend on a scoped Ingress.
    cluster = models.CharField(max_length=253, blank=True)
    namespace = models.CharField(max_length=253, blank=True)
    ingress = models.CharField(max_length=253, blank=True)
    service = models.CharField(max_length=253, blank=True)
    service_port = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1),MaxValueValidator(65535)])
    ingress_host = models.CharField(max_length=253, blank=True)
    ingress_path = models.CharField(max_length=253, blank=True)
    natural_key_field_names = ["endpoint","path"]

    class Meta(InventoryModel.Meta):
        unique_together = [("endpoint","path")]

    def clean(self):
        super().clean()
        refs = [self.cluster,self.namespace,self.ingress,self.service,self.service_port,self.ingress_host,self.ingress_path]
        if any(refs) and not all(refs):
            raise ValidationError("Kubernetes route mapping must be complete.")
        if not self.path.startswith("/") or (self.ingress_path and not self.ingress_path.startswith("/")):
            raise ValidationError("Paths must begin with /.")

    def get_absolute_url(self, api=False):
        return reverse("plugins:waf_insights:dashboard") + "?endpoint=" + str(self.endpoint_id)
