"""Integration tests with native Nautobot objects and real Object Permissions."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from nautobot.ipam.models import IPAddress
from nautobot.load_balancers.models import CertificateProfile, HealthCheckMonitor, LoadBalancerPool, LoadBalancerPoolMember, VirtualServer
from nautobot.users.models import ObjectPermission

from jobs.load_balancer_lab import import_inventory


class LBInsightsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        import_inventory(dry_run=False)
        cls.api = VirtualServer.objects.get(name="LB-LAB-api-https")
        cls.legacy = VirtualServer.objects.get(name="LB-LAB-api-legacy-tcp")
        cls.shop = VirtualServer.objects.get(name="LB-LAB-shop-https")
        cls.api_cert = CertificateProfile.objects.get(name="LB-LAB-api-clienttls")
        cls.server_cert = CertificateProfile.objects.get(name="LB-LAB-api-servertls")
        cls.pool = cls.api.load_balancer_pool
        cls.member = LoadBalancerPoolMember.objects.get(label="LB-LAB-api-01")
        cls.admin = get_user_model().objects.create_superuser(username="insights-admin", password=None)
        cls.restricted = get_user_model().objects.create_user(username="insights-restricted", password=None)
        cls.partial = get_user_model().objects.create_user(username="insights-partial", password=None)
        cls.unprivileged = get_user_model().objects.create_user(username="insights-unprivileged", password=None)

        def grant(user, model, pk, label):
            perm = ObjectPermission.objects.create(name=label, actions=["view"], constraints={"pk": str(pk)})
            perm.object_types.add(ContentType.objects.get_for_model(model))
            perm.users.add(user)

        grant(cls.restricted, VirtualServer, cls.api.pk, "Insights restricted virtual server")
        grant(cls.partial, VirtualServer, cls.api.pk, "Insights partial virtual server")
        grant(cls.partial, LoadBalancerPool, cls.pool.pk, "Insights partial pool")
        grant(cls.partial, LoadBalancerPoolMember, cls.member.pk, "Insights partial member")
        grant(cls.partial, IPAddress, cls.api.vip_id, "Insights partial VIP IP")
        grant(cls.partial, CertificateProfile, cls.api_cert.pk, "Insights partial certificate")

    def dashboard(self, user=None, **params):
        self.client.force_login(user or self.admin)
        return self.client.get(reverse("plugins:lb_insights:dashboard"), params)

    def test_dashboard_render_and_fleet_counts_use_unique_objects(self):
        response = self.dashboard(vs=self.api.pk)
        self.assertEqual(response.status_code, 200)
        summary = response.context["summary"]
        self.assertEqual((summary["servers"], summary["enabled"], summary["disabled"]), (4, 3, 1))
        self.assertEqual(summary["pools"], 3)
        self.assertEqual(summary["members"]["total"], 7)
        self.assertEqual((summary["members"]["active"], summary["members"]["maintenance"], summary["members"]["failed"]), (5, 1, 1))
        self.assertEqual(summary["certificates"], 3)
        self.assertContains(response, "Inventory status only")
        self.assertContains(response, "192.0.2.20:443")
        self.assertContains(response, "198.51.100.23:8443")
        self.assertContains(response, "LB-LAB-api-servertls")
        self.assertContains(response, "LB-LAB-api-legacy-tcp")
        detail = response.context["detail"]
        self.assertEqual(detail["pool"]["label"], "LB-LAB-api-https")
        self.assertEqual(detail["pool"]["algorithm"], "Least Connections")
        self.assertEqual(detail["snat_pool"]["label"], "203.0.113.0/28")
        self.assertEqual(detail["shared_count"], 1)
        self.assertEqual(detail["member_stats"]["total"], 3)
        self.assertEqual(len(detail["certificates"]), 2)
        self.assertEqual(len(detail["ha_devices"]), 2)

    def test_search_filters_and_selection(self):
        response = self.dashboard(q="192.0.2.20:443")
        self.assertEqual(response.context["summary"]["servers"], 1)
        self.assertEqual(response.context["detail"]["id"], self.api.pk)
        response = self.dashboard(q="192.0.2.20")
        self.assertEqual(response.context["summary"]["servers"], 2)
        self.assertEqual(response.context["summary"]["pools"], 1)
        self.assertEqual(response.context["summary"]["members"]["total"], 3)
        response = self.dashboard(enabled="disabled", vs=self.api.pk)
        self.assertEqual(response.context["detail"]["id"], self.legacy.pk)
        self.assertFalse(response.context["detail"]["enabled"])
        response = self.dashboard(protocol="udp")
        self.assertEqual(response.context["summary"]["servers"], 1)
        self.assertEqual(response.context["detail"]["listener"], "192.0.2.53:53")
        response = self.dashboard(q="shop.lb-lab.example")
        self.assertEqual(response.context["detail"]["id"], self.shop.pk)
        response = self.dashboard(q="no-matching-name")
        self.assertEqual(response.context["summary"]["servers"], 0)
        self.assertIsNone(response.context["detail"])
        self.assertContains(response, "No visible virtual servers match")

    def test_certificate_expiry_filter_and_no_key_paths(self):
        self.server_cert.expiration_date = timezone.now() + timedelta(days=5)
        self.server_cert.key_file_path = "/private/DO-NOT-DISPLAY.key"
        self.server_cert.save()
        response = self.dashboard(certificate="due", vs=self.api.pk)
        self.assertEqual(response.context["summary"]["servers"], 2)
        self.assertEqual(response.context["summary"]["cert_due"], 1)
        self.assertContains(response, "Expires within 30 days")
        self.assertNotContains(response, "DO-NOT-DISPLAY.key")
        self.server_cert.expiration_date = timezone.now() - timedelta(days=1)
        self.server_cert.save()
        response = self.dashboard(certificate="expired")
        self.assertEqual(response.context["summary"]["cert_expired"], 1)
        self.assertContains(response, "Expired")

    def test_member_monitor_override(self):
        monitor = HealthCheckMonitor.objects.get(name="LB-LAB-dns-53")
        self.member.health_check_monitor = monitor
        self.member.validated_save()
        detail = self.dashboard(vs=self.api.pk).context["detail"]
        card = next(m for m in detail["members"] if m["label"] == "LB-LAB-api-01")
        self.assertEqual(card["monitor_source"], "Member override")
        self.assertEqual(card["monitor"]["type"], "DNS")

    def test_native_detail_tab_and_direct_view(self):
        self.client.force_login(self.admin)
        native = self.client.get(self.api.get_absolute_url())
        self.assertEqual(native.status_code, 200)
        self.assertContains(native, "Visual Overview")
        url = reverse("plugins:lb_insights:visual", kwargs={"pk": self.api.pk})
        self.assertContains(native, url)
        visual = self.client.get(url)
        self.assertEqual(visual.status_code, 200)
        self.assertEqual(visual.context["active_tab"], "lb_insights_visual")
        self.assertContains(visual, "LB-LAB-api-03")
        self.assertContains(visual, "Configured monitor parameters")

    def test_rbac_no_hidden_relations_or_filter_results(self):
        response = self.dashboard(self.restricted, vs=self.api.pk)
        self.assertEqual(response.status_code, 200)
        summary = response.context["summary"]
        self.assertEqual(summary["servers"], 1)
        self.assertEqual(summary["pools"], 0)
        self.assertEqual(summary["members"]["total"], 0)
        self.assertEqual(summary["certificates"], 0)
        self.assertNotContains(response, "LB-LAB-shop-https")
        self.assertNotContains(response, "198.51.100.21")
        self.assertNotContains(response, "192.0.2.20")
        self.assertNotContains(response, "LB-LAB-api-clienttls")
        self.assertNotContains(response, "LB-LAB-bigip-ha")
        self.assertNotContains(response, "203.0.113.0")
        self.assertIsNone(response.context["detail"]["pool"])
        self.assertEqual(self.dashboard(self.restricted, q="192.0.2.20").context["summary"]["servers"], 0)
        self.assertEqual(self.dashboard(self.restricted, tenant=self.api.tenant_id).context["summary"]["servers"], 0)
        url = reverse("plugins:lb_insights:visual", kwargs={"pk": self.shop.pk})
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.dashboard(self.unprivileged).status_code, 403)

    def test_rbac_counts_only_visible_pool_members_and_certificates(self):
        response = self.dashboard(self.partial, vs=self.api.pk)
        self.assertEqual(response.context["summary"]["pools"], 1)
        self.assertEqual(response.context["summary"]["members"]["total"], 1)
        self.assertEqual(response.context["summary"]["certificates"], 1)
        self.assertContains(response, "LB-LAB-api-01")
        self.assertNotContains(response, "LB-LAB-api-03")
        self.assertNotContains(response, "LB-LAB-api-servertls")
        self.assertContains(response, "192.0.2.20:443")
        self.assertNotContains(response, "198.51.100.21")
        self.assertNotContains(response, "203.0.113.0")
        response = self.client.get(reverse("plugins:lb_insights:visual", kwargs={"pk": self.api.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "LB-LAB-api-01")
        self.assertNotContains(response, "LB-LAB-api-03")

    def test_pagination_filters_and_read_only(self):
        for index in range(25):
            VirtualServer(
                name=f"LB-LAB-extra-{index:02d}", vip=self.api.vip, port=11000 + index,
                protocol="tcp", load_balancer_type="layer4", load_balancer_pool=self.pool,
                tenant=self.api.tenant, device_redundancy_group=self.api.device_redundancy_group,
            ).validated_save()
        response = self.dashboard(tenant=self.api.tenant_id, ha_group=self.api.device_redundancy_group_id,
                                  enabled="enabled")
        self.assertEqual(response.context["summary"]["servers"], 28)
        self.assertEqual(response.context["summary"]["pools"], 3)
        self.assertEqual(response.context["summary"]["members"]["total"], 7)
        self.assertEqual(len(response.context["rows"]), 25)
        self.assertIn("enabled=enabled", response.context["next_url"])
        response = self.client.get(response.context["next_url"])
        self.assertEqual(len(response.context["rows"]), 3)
        self.assertEqual(response.context["page"].number, 2)
        self.assertEqual(self.client.post(reverse("plugins:lb_insights:dashboard")).status_code, 405)
        self.assertEqual(self.client.post(reverse("plugins:lb_insights:visual", kwargs={"pk": self.api.pk})).status_code, 405)
