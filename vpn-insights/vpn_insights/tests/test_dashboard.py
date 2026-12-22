from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from nautobot.extras.models import Status
from nautobot.ipam.models import Prefix, Namespace
from nautobot.users.models import ObjectPermission
from nautobot.vpn.models import VPN, VPNProfile, VPNTunnel, VPNTunnelEndpoint

from jobs.vpn_lab import import_inventory


class VPNInsightsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        import_inventory(dry_run=False)
        cls.tunnel = VPNTunnel.objects.get(name="VPN-LAB-dc-north-stockholm")
        cls.admin = get_user_model().objects.create_superuser(username="vpn-insights-admin", password=None)
        cls.limited = get_user_model().objects.create_user(username="vpn-insights-limited", password=None)
        cls.partial = get_user_model().objects.create_user(username="vpn-insights-partial", password=None)
        cls.none = get_user_model().objects.create_user(username="vpn-insights-none", password=None)
        for user, obj in ((cls.limited, cls.tunnel), (cls.partial, cls.tunnel),
                          (cls.partial, cls.tunnel.endpoint_a)):
            perm = ObjectPermission.objects.create(name=f"{user.username}-{obj.pk}", actions=["view"],
                                                   constraints={"pk": str(obj.pk)})
            perm.object_types.add(ContentType.objects.get_for_model(obj))
            perm.users.add(user)

    def dashboard(self, user=None, **params):
        self.client.force_login(user or self.admin)
        return self.client.get(reverse("plugins:vpn_insights:dashboard"), params)

    def test_inventory_and_graph(self):
        response = self.dashboard(tunnel=self.tunnel.pk)
        self.assertEqual(response.status_code, 200)
        s = response.context["summary"]
        self.assertEqual((s["total"], s["up"], s["down"], s["maintenance"], s["other"]), (24, 18, 4, 2, 0))
        self.assertEqual((s["endpoints"], s["vpns"]), (14, 2))
        self.assertEqual(len(response.context["graph"]), 2)
        self.assertTrue(all(len(g["links"]) == 12 for g in response.context["graph"]))
        self.assertContains(response, "VPN-LAB-stockholm-gw")
        self.assertContains(response, "vpn-stockholm.lab.example")
        self.assertContains(response, "198.51.100.0/28")
        self.assertContains(response, "AES-256-GCM")
        self.assertContains(response, "IKEv2")
        self.assertContains(response, "Recorded status only")
        self.assertEqual(response.context["detail"]["id"], self.tunnel.pk)

    def test_filters_and_search(self):
        response = self.dashboard(status="down")
        self.assertEqual(response.context["summary"]["total"], 4)
        self.assertEqual(response.context["summary"]["down"], 4)
        response = self.dashboard(q="vpn-stockholm.lab.example")
        self.assertEqual(response.context["summary"]["total"], 2)
        response = self.dashboard(vpn=self.tunnel.vpn_id)
        self.assertEqual(response.context["summary"]["total"], 12)
        response = self.dashboard(q="not-found")
        self.assertEqual(response.context["summary"]["total"], 0)
        self.assertIsNone(response.context["detail"])

    def test_rbac_hides_graph_and_relationships(self):
        response = self.dashboard(self.limited)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["summary"]["total"], 1)
        self.assertEqual(response.context["summary"]["endpoints"], 0)
        self.assertEqual(response.context["summary"]["vpns"], 0)
        self.assertIsNone(response.context["detail"]["a"])
        self.assertNotContains(response, "vpn-stockholm.lab.example")
        self.assertNotContains(response, "198.51.100.0/28")
        self.assertNotContains(response, "AES-256-GCM")
        self.assertEqual(self.dashboard(self.limited, q="vpn-stockholm.lab.example").context["summary"]["total"], 0)
        self.assertEqual(self.dashboard(self.limited, vpn=self.tunnel.vpn_id).context["summary"]["total"], 0)
        response = self.dashboard(self.partial)
        self.assertEqual(response.context["summary"]["endpoints"], 1)
        self.assertContains(response, "vpn-dc-north.lab.example")
        self.assertNotContains(response, "VPN-LAB-dc-north-gw")
        self.assertNotContains(response, "203.0.113.0/28")
        self.assertEqual(self.dashboard(self.none).status_code, 403)

    def test_native_tab_and_safe_methods(self):
        self.client.force_login(self.admin)
        native = self.client.get(self.tunnel.get_absolute_url())
        self.assertEqual(native.status_code, 200)
        self.assertContains(native, "Visual Overview")
        url = reverse("plugins:vpn_insights:visual", kwargs={"pk": self.tunnel.pk})
        self.assertContains(native, url)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_tab"], "vpn_insights_visual")
        self.assertContains(response, "198.51.100.0/28")
        self.assertEqual(self.client.post(reverse("plugins:vpn_insights:dashboard"), {}).status_code, 405)
        self.client.force_login(self.limited)
        hidden = VPNTunnel.objects.exclude(pk=self.tunnel.pk).first()
        self.assertEqual(self.client.get(reverse("plugins:vpn_insights:visual", kwargs={"pk": hidden.pk})).status_code, 404)

    def test_secrets_and_profile_inheritance_not_assumed(self):
        other = VPNProfile.objects.get(name="VPN-LAB-partner")
        self.tunnel.vpn_profile = other
        self.tunnel.validated_save()
        detail = self.dashboard(tunnel=self.tunnel.pk).context["detail"]
        by_name = {p["label"]: p["sources"] for p in detail["profiles"]}
        self.assertEqual(by_name["VPN-LAB-partner"], "Tunnel")
        self.assertEqual(by_name["VPN-LAB-standard"], "VPN (configured separately)")

    def test_other_status_and_pagination(self):
        status = Status.objects.create(name="VPN-LAB-Unmapped", color="aaaaaa")
        status.content_types.add(ContentType.objects.get_for_model(VPNTunnel))
        VPNTunnel.objects.create(name="ZZ-extra", status=status)
        response = self.dashboard()
        self.assertEqual(response.context["summary"]["total"], 25)
        self.assertEqual(response.context["summary"]["other"], 1)
        self.assertEqual(len(response.context["rows"]), 24)
        self.assertEqual(len(self.dashboard(page=2).context["rows"]), 1)
        response = self.dashboard(status="other")
        self.assertEqual(response.context["summary"]["total"], 1)
        self.assertIsNone(response.context["detail"]["a"])

    def test_import_idempotent_and_collision(self):
        self.assertFalse(import_inventory(dry_run=False))
        self.tunnel.description = "Manually edited"
        self.tunnel.save()
        with self.assertRaises(ValueError):
            import_inventory(dry_run=False)
        self.tunnel.refresh_from_db()
        self.assertEqual(self.tunnel.description, "Manually edited")


class VPNLabDryRunTests(TestCase):
    def test_dry_run_rolls_back(self):
        self.assertTrue(import_inventory(dry_run=True))
        self.assertFalse(Namespace.objects.filter(name="VPN-LAB").exists())
        self.assertFalse(VPNTunnel.objects.filter(name__startswith="VPN-LAB-").exists())
        self.assertFalse(VPNTunnelEndpoint.objects.filter(source_fqdn__endswith=".lab.example").exists())
