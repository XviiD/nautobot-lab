from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from nautobot.users.models import ObjectPermission
from nautobot.load_balancers.models import VirtualServer

from jobs.waf_lab import import_inventory
from jobs.load_balancer_lab import import_inventory as import_lb
from jobs.kubernetes_lab import import_inventory as import_k8s
from k8s_insights.models import KubeIngress,KubeCluster,KubeNamespace
from waf_insights.models import WafGateway,WafPolicy,WafEndpoint,WafRoute,WafInstance
from waf_insights import services


class WafTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        import_lb(dry_run=False)
        import_k8s(dry_run=False)
        import_inventory(dry_run=False)
        cls.admin=get_user_model().objects.create_superuser(username="waf-admin",password=None)
        cls.limited=get_user_model().objects.create_user(username="waf-limited",password=None)
        cls.ep=WafEndpoint.objects.get(name="WAF-LAB-shop-prod")
        cls.route=WafRoute.objects.get(endpoint=cls.ep,path="/api")
        cls.lb=VirtualServer.objects.get(name="LB-LAB-shop-https")
        cls.ing=KubeIngress.objects.get(namespace__cluster__name="K8S-LAB-prod",namespace__name="apps",name="shop")
        for obj in (cls.ep.gateway,cls.ep,cls.route):
            perm=ObjectPermission.objects.create(name=f"waf-{obj.pk}",actions=["view"],constraints={"pk":str(obj.pk)})
            perm.object_types.add(ContentType.objects.get_for_model(obj))
            perm.users.add(cls.limited)

    def get(self,user=None,**params):
        self.client.force_login(user or self.admin)
        return self.client.get(reverse("plugins:waf_insights:dashboard"),params)

    def test_dashboard_counts_and_filter(self):
        r=self.get(endpoint=self.ep.pk)
        self.assertEqual(r.status_code,200)
        s=r.context["summary"]
        self.assertEqual((s["gateways"],s["instances"],s["healthy"],s["total"]),(4,10,7,20))
        self.assertEqual((s["blocking"],s["detection"],s["disabled"],s["unknown"]),(11,3,5,1))
        self.assertContains(r,"WAF Insights")
        self.assertContains(r,"Recorded instance health")
        self.assertEqual(self.get(q="SHOP.LAB.EXAMPLE").context["summary"]["total"],2)
        self.assertEqual(self.get(mode="blocking").context["summary"]["total"],11)
        self.assertEqual(self.get(gateway="invalid").context["summary"]["total"],0)
        self.assertEqual(self.get(exposure="internal").context["summary"]["total"],3)

    def test_exact_cross_app_topology_and_reverse_links(self):
        r=self.get(endpoint=self.ep.pk)
        d=r.context["detail"]
        self.assertEqual(d["lb"].pk,self.lb.pk)
        api=next(row for row in d["routes"] if row["route"].path=="/api")
        self.assertEqual(api["k8s"]["ingress"].pk,self.ing.pk)
        self.assertEqual(api["k8s"]["service"].name,"api")
        self.assertEqual((api["k8s"]["ready"],api["k8s"]["total"]),(3,4))
        self.assertContains(r,"LB-LAB-shop-https")
        self.assertContains(r,"api-01")
        self.assertContains(r,"SELECTOR-MATCHED PODS")
        self.assertEqual(services.links_for_lb(self.lb,self.admin)[0]["url"],services.endpoint_url(self.ep))
        self.assertEqual(services.links_for_ingress(self.ing,self.admin)[0]["url"],services.endpoint_url(self.ep))
        self.assertContains(self.client.get(reverse("plugins:lb_insights:visual",kwargs={"pk":self.lb.pk})),"Declared WAF applications:")
        self.assertContains(self.client.get(self.ing.get_absolute_url()),"Declared WAF applications:")

    def test_coverage_is_scoped_and_unresolved_not_claimed_unprotected(self):
        rows=self.get().context["coverage"]
        self.assertEqual(len(rows),6)
        lb_rows=services.lb_coverage(self.admin)
        self.assertEqual(len(lb_rows),2)
        self.assertTrue(all(r["state"]=="Blocking declared" for r in lb_rows))
        self.assertEqual(sum(r["state"]=="Blocking declared" for r in rows),3)
        self.assertEqual(sum(r["state"]=="Detection only" for r in rows),2)
        self.assertEqual(sum(r["state"].startswith("Unknown") for r in rows),1)
        self.route.service_port=8888
        self.route.save()
        self.assertIsNone(services.k8s_route(self.route,self.admin))

    def test_related_and_ancestor_permissions(self):
        r=self.get(self.limited,endpoint=self.ep.pk)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.context["summary"]["total"],1)
        self.assertEqual(r.context["summary"]["unknown"],1)
        self.assertEqual(r.context["summary"]["instances"],0)
        self.assertEqual(r.context["coverage"],[])
        self.assertEqual(r.context["lb_coverage"],[])
        self.assertIsNone(r.context["detail"]["policy"])
        self.assertIsNone(r.context["detail"]["lb"])
        self.assertIsNone(r.context["detail"]["routes"][0]["k8s"])
        self.assertNotContains(r,"LB-LAB-shop-https")
        self.assertNotContains(r,"api-01")
        self.assertNotContains(r,"WAF-LAB-standard")
        self.assertNotContains(r,"WAF-LAB-edge-test")
        self.assertEqual(services.links_for_lb(self.lb,self.limited),[])
        self.assertEqual(services.links_for_ingress(self.ing,self.limited),[])
        self.assertEqual(self.get(self.limited,mode="blocking").context["summary"]["total"],0)
        self.ep.gateway.delete()
        self.assertEqual(self.get(self.limited).context["summary"]["total"],0)

    def test_read_only_and_idempotent_collision(self):
        self.get()
        self.assertEqual(self.client.post(reverse("plugins:waf_insights:dashboard"),{}).status_code,405)
        self.assertFalse(import_inventory(dry_run=False))
        self.ep.config_state="drift"
        self.ep.save()
        with self.assertRaises(ValueError):
            import_inventory(dry_run=False)
        self.ep.refresh_from_db()
        self.assertEqual(self.ep.config_state,"drift")


class WafDryRunTests(TestCase):
    def test_no_persisted_records(self):
        self.assertTrue(import_inventory(dry_run=True))
        for model in WafGateway,WafPolicy,WafEndpoint,WafRoute,WafInstance:
            self.assertFalse(model.objects.exists())

    def test_standalone_import_does_not_create_kubernetes_or_load_balancers(self):
        import_inventory(dry_run=False)
        self.assertFalse(KubeCluster.objects.exists())
        self.assertFalse(VirtualServer.objects.exists())
