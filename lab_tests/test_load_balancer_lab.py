"""Integration tests against an isolated Nautobot 3.x test database."""
from tempfile import TemporaryDirectory
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from nautobot.dcim.models import DeviceRedundancyGroup
from nautobot.ipam.models import Namespace, IPAddress
from nautobot.load_balancers.models import (
    CertificateProfile, HealthCheckMonitor, LoadBalancerPool,
    LoadBalancerPoolMember, VirtualServer,
)
from nautobot.tenancy.models import Tenant
import yaml

from jobs.load_balancer_lab import ImportLoadBalancerLab, SOURCE, import_inventory


class LoadBalancerLabTests(TestCase):
    def test_job_dry_run_does_not_create_records(self):
        counts = ImportLoadBalancerLab().run(dry_run=True)
        self.assertEqual(counts["VirtualServer created"], 4)
        self.assertFalse(Namespace.objects.filter(name="LB-LAB").exists())
        self.assertFalse(Tenant.objects.filter(name="LB-LAB").exists())
        self.assertFalse(VirtualServer.objects.filter(name__startswith="LB-LAB-").exists())

    def test_import_relationships_and_repeat_no_duplicates(self):
        counts = ImportLoadBalancerLab().run(dry_run=False)
        self.assertEqual(counts["VirtualServer created"], 4)
        self.assertEqual(counts["LoadBalancerPool created"], 3)
        self.assertEqual(counts["LoadBalancerPoolMember created"], 7)
        tenant = Tenant.objects.get(name="LB-LAB")
        namespace = Namespace.objects.get(name="LB-LAB")
        self.assertEqual(IPAddress.objects.filter(parent__namespace=namespace).count(), 10)
        self.assertEqual(HealthCheckMonitor.objects.filter(tenant=tenant).count(), 3)
        self.assertEqual(CertificateProfile.objects.filter(tenant=tenant).count(), 3)
        ha = DeviceRedundancyGroup.objects.get(name="LB-LAB-bigip-ha")
        self.assertEqual(ha.devices.count(), 2)
        self.assertEqual(ha.failover_strategy, "active-passive")
        api = VirtualServer.objects.get(name="LB-LAB-api-https")
        self.assertEqual(api.vip.host, "192.0.2.20")
        self.assertEqual(api.port, 443)
        self.assertEqual(api.device_redundancy_group, ha)
        self.assertEqual(str(api.source_nat_pool.prefix), "203.0.113.0/28")
        self.assertEqual(api.load_balancer_pool.load_balancing_algorithm, "least_connections")
        self.assertEqual(api.load_balancer_pool.health_check_monitor.health_check_type, "https")
        self.assertEqual(api.load_balancer_pool.load_balancer_pool_members.count(), 3)
        self.assertEqual(api.certificate_profiles.count(), 2)
        statuses = list(LoadBalancerPoolMember.objects.filter(tenant=tenant).values_list("status__name", flat=True))
        self.assertCountEqual(statuses, ["Active"] * 5 + ["Failed", "Maintenance"])
        legacy = VirtualServer.objects.get(name="LB-LAB-api-legacy-tcp")
        self.assertFalse(legacy.enabled)
        self.assertEqual(legacy.vip, api.vip)
        self.assertEqual(legacy.load_balancer_pool, api.load_balancer_pool)
        self.assertFalse(import_inventory(dry_run=False))
        self.assertEqual(VirtualServer.objects.filter(tenant=tenant).count(), 4)
        self.assertEqual(LoadBalancerPoolMember.objects.filter(tenant=tenant).count(), 7)

        # Verify the native list/detail views can actually display the data.
        user = get_user_model().objects.create_superuser(username="lb-lab-test-admin", password=None)
        self.client.force_login(user)
        # Nautobot 3.x list rows are loaded dynamically; validate the page
        # and the underlying native API rather than requiring rows in HTML.
        self.assertEqual(self.client.get(reverse("load_balancers:virtualserver_list")).status_code, 200)
        response = self.client.get("/api/load-balancers/virtual-servers/?name=LB-LAB-api-https",
                                   HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertIn("LB-LAB-api-https", [row["name"] for row in response.json()["results"]])
        self.assertContains(self.client.get(reverse("load_balancers:virtualserver", kwargs={"pk": api.pk})),
                            "LB-LAB-api-https")

    def test_collision_rolls_back_without_overwriting(self):
        original = LoadBalancerPool.objects.create(name="LB-LAB-shop-http", load_balancing_algorithm="url_hash")
        with self.assertRaisesMessage(ValueError, "existing load_balancing_algorithm differs"):
            import_inventory(dry_run=False)
        original.refresh_from_db()
        self.assertEqual(original.load_balancing_algorithm, "url_hash")
        self.assertFalse(Tenant.objects.filter(name="LB-LAB").exists())
        self.assertFalse(Namespace.objects.filter(name="LB-LAB").exists())

    def test_reject_non_documentation_range(self):
        data = yaml.safe_load(SOURCE.read_text())
        data["prefixes"]["frontend"] = "10.0.0.0/24"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "unsafe.yaml"
            path.write_text(yaml.safe_dump(data))
            with self.assertRaisesMessage(ValueError, "outside reserved documentation ranges"):
                import_inventory(dry_run=False, path=path)
        self.assertFalse(Namespace.objects.filter(name="LB-LAB").exists())
