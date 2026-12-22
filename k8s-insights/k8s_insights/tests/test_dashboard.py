from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase, SimpleTestCase
from django.urls import reverse
from nautobot.users.models import ObjectPermission

from jobs.kubernetes_lab import import_inventory
from k8s_insights import policy
from k8s_insights.models import (KubeCluster,KubeNamespace,KubeWorkload,KubePod,KubeContainer,
                                 KubeService,KubeIngress,KubeNetworkPolicy)


class KubernetesInsightsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        import_inventory(dry_run=False)
        cls.prod=KubeCluster.objects.get(name="K8S-LAB-prod")
        cls.test=KubeCluster.objects.get(name="K8S-LAB-test")
        cls.ns=KubeNamespace.objects.get(cluster=cls.prod,name="apps")
        cls.other_ns=KubeNamespace.objects.get(cluster=cls.prod,name="payments")
        cls.pod=KubePod.objects.get(namespace=cls.ns,name="api-01")
        cls.admin=get_user_model().objects.create_superuser(username="k8s-admin",password=None)
        cls.limited=get_user_model().objects.create_user(username="k8s-limited",password=None)
        cls.partial=get_user_model().objects.create_user(username="k8s-partial",password=None)
        cls.no_scope=get_user_model().objects.create_user(username="k8s-no-scope",password=None)

        def grant(user,obj):
            perm=ObjectPermission.objects.create(name=f"{user.username}-{obj.pk}",actions=["view"],constraints={"pk":str(obj.pk)})
            perm.object_types.add(ContentType.objects.get_for_model(obj))
            perm.users.add(user)
        for obj in (cls.prod,cls.ns,cls.pod):
            grant(cls.limited,obj)
            grant(cls.partial,obj)
        grant(cls.partial,KubeNetworkPolicy.objects.get(namespace=cls.ns,name="api-to-payments"))
        # Visibility of a pod alone must not reveal hidden namespaces or cluster.
        grant(cls.no_scope,cls.prod)
        grant(cls.no_scope,cls.pod)

    def dashboard(self,user=None,**params):
        self.client.force_login(user or self.admin)
        return self.client.get(reverse("plugins:k8s_insights:dashboard"),params)

    def test_inventory_and_health_summary(self):
        r=self.dashboard(pod=self.pod.pk)
        self.assertEqual(r.status_code,200)
        s=r.context["summary"]
        self.assertEqual((s["clusters"],s["namespaces"],s["workloads"]), (2,10,32))
        self.assertEqual((s["total"],s["healthy"],s["degraded"],s["pending"],s["failed"],s["other"]), (90,81,5,2,2,0))
        self.assertEqual((s["containers"],s["restarts"],s["services"],s["ingresses"],s["policies"]), (132,19,26,4,30))
        self.assertEqual(len(r.context["workload_rows"]),32)
        self.assertContains(r,"Recorded inventory, not live monitoring")
        self.assertContains(r,"Workload health")
        self.assertContains(r,"Network policy visualization")
        self.assertContains(r,"registry.lab.example/apps/api")
        self.assertContains(r,"shop.lab.example")
        self.assertContains(r,"payment-api")
        d=r.context["detail"]
        self.assertEqual(d["id"],self.pod.pk)
        selected=next(row for row in r.context["rows"] if row["selected"])
        self.assertEqual((selected["policy_in"],selected["policy_out"]),(2,3))
        self.assertEqual([x["service"]["label"] for x in d["routes"]],["api"])
        self.assertEqual((d["ingress"]["selected"],d["egress"]["selected"]),(2,3))
        outbound=next(p for p in d["egress"]["policies"] if p["object"]["label"]=="api-to-payments")
        self.assertEqual(outbound["rules"][0]["peers"][0]["count"],4)
        self.assertEqual(outbound["rules"][1]["peers"][0]["count"],3)

    def test_filters_and_pagination(self):
        self.assertEqual(self.dashboard(cluster=self.prod.pk).context["summary"]["total"],45)
        self.assertEqual(self.dashboard(namespace=self.ns.pk).context["summary"]["total"],13)
        self.assertEqual(self.dashboard(workload=self.pod.workload_id).context["summary"]["total"],4)
        self.assertEqual(self.dashboard(health="degraded").context["summary"]["total"],5)
        self.assertEqual(self.dashboard(health="pending").context["summary"]["total"],2)
        self.assertEqual(self.dashboard(health="failed").context["summary"]["total"],2)
        self.assertEqual(self.dashboard(q="no-match").context["summary"]["total"],0)
        self.assertEqual(self.dashboard(q="REGISTRY.LAB.EXAMPLE/APPS/API").context["summary"]["total"],8)
        self.assertEqual(len(self.dashboard(page=2).context["rows"]),25)
        self.assertEqual(len(self.dashboard(page=4).context["rows"]),15)
        self.assertEqual(self.dashboard(cluster="not-a-uuid").context["summary"]["total"],0)

    def test_permissions_contain_ancestors_and_related_objects(self):
        r=self.dashboard(self.limited,pod=self.pod.pk)
        self.assertEqual(r.status_code,200)
        s=r.context["summary"]
        self.assertEqual((s["clusters"],s["namespaces"],s["total"],s["containers"],s["policies"],s["services"]), (1,1,1,0,0,0))
        self.assertNotContains(r,"K8S-LAB-test")
        self.assertNotContains(r,"registry.lab.example")
        self.assertNotContains(r,"shop.lab.example")
        self.assertNotContains(r,"api-to-payments")
        self.assertEqual(r.context["detail"]["egress"]["selected"],0)
        self.assertIsNone(r.context["detail"]["workload"])
        # A visible policy may declare selectors, but hidden pod names must not be resolved.
        r=self.dashboard(self.partial)
        self.assertContains(r,"api-to-payments")
        self.assertNotContains(r,"payments/payment-api-01")
        self.assertEqual(r.context["detail"]["egress"]["policies"][0]["rules"][0]["peers"][0]["count"],0)
        self.assertEqual(self.dashboard(self.limited,q="registry.lab.example").context["summary"]["total"],0)
        self.assertEqual(self.dashboard(self.limited,workload=self.pod.workload_id).context["summary"]["total"],0)
        self.assertEqual(self.dashboard(self.no_scope).context["summary"]["total"],0)

    def test_object_inventory_and_safe_methods(self):
        self.client.force_login(self.admin)
        r=self.client.get(reverse("plugins:k8s_insights:inventory"),{"kind":"kubepod"})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.context["page"].paginator.count,90)
        self.assertContains(r,"K8S-LAB-prod")
        r=self.client.get(self.pod.get_absolute_url())
        self.assertContains(r,"Network policy visualization")
        self.assertContains(r,"api-to-payments")
        self.assertContains(r,"shop.lab.example")
        self.assertEqual(self.client.post(reverse("plugins:k8s_insights:dashboard"),{}).status_code,405)
        self.client.force_login(self.limited)
        hidden=KubePod.objects.get(namespace=self.other_ns,name="payment-api-01")
        self.assertEqual(self.client.get(hidden.get_absolute_url()).status_code,404)
        self.assertEqual(self.client.get(self.pod.get_absolute_url()).status_code,200)

    def test_import_idempotent_and_collision(self):
        self.assertFalse(import_inventory(dry_run=False))
        self.pod.reason="manual edit"
        self.pod.save()
        with self.assertRaises(ValueError):
            import_inventory(dry_run=False)
        self.pod.refresh_from_db()
        self.assertEqual(self.pod.reason,"manual edit")

    def test_workload_namespace_validation(self):
        w=KubeWorkload.objects.filter(namespace=self.other_ns).first()
        self.pod.workload=w
        with self.assertRaises(ValidationError):
            self.pod.full_clean()

    def test_network_policy_same_namespace_and_external_cidr(self):
        p=KubeNetworkPolicy.objects.get(namespace=self.ns,name="web-to-api")
        api_other=KubePod.objects.get(namespace__cluster=self.test,namespace__name="apps",name="api-01")
        peer=p.egress[0]["to"][0]
        self.assertTrue(policy.peer_matches(peer,self.ns,self.pod))
        self.assertFalse(policy.peer_matches(peer,self.ns,api_other))
        # Explicit ipBlock should remain a declaration, not be treated as a pod selector.
        pay=KubePod.objects.get(namespace=self.other_ns,name="payment-api-01")
        r=self.dashboard(workload=pay.workload_id,pod=pay.pk)
        self.assertContains(r,"203.0.113.0/28 except 203.0.113.8/30")
        self.assertContains(r,"Declared policy only")


class KubernetesLabDryRunTests(TestCase):
    def test_dry_run_rolls_back(self):
        self.assertTrue(import_inventory(dry_run=True))
        self.assertFalse(KubeCluster.objects.exists())
        self.assertFalse(KubeContainer.objects.exists())


class SelectorTests(SimpleTestCase):
    def test_expressions_and_empty(self):
        self.assertTrue(policy.matches({},{"app":"api"}))
        s={"matchLabels":{"app":"api"},"matchExpressions":[{"key":"zone","operator":"In","values":["frontend"]},
                     {"key":"stage","operator":"NotIn","values":["dev"]},
                     {"key":"debug","operator":"DoesNotExist"}]}
        self.assertTrue(policy.matches(s,{"app":"api","zone":"frontend"}))
        self.assertFalse(policy.matches(s,{"app":"api","zone":"frontend","debug":"yes"}))
        self.assertFalse(policy.matches({"unknown":{}},{}))
        self.assertFalse(policy.matches({"matchExpressions":[{"key":"app","operator":"In","values":[]}]},{}))

    def test_policy_types_and_rule_semantics(self):
        from types import SimpleNamespace
        self.assertEqual(policy.types(SimpleNamespace(policy_types=[],egress=[])),["Ingress"])
        self.assertEqual(policy.types(SimpleNamespace(policy_types=[],egress=[{}])),["Ingress","Egress"])
        p=SimpleNamespace(policy_types=["Egress"],egress=[{}],ingress=[],namespace=SimpleNamespace(name="apps"))
        card=policy.rule_cards(p,"Egress")[0]
        self.assertEqual(card["ports"],["All ports"])
        self.assertEqual(card["peers"][0]["text"],"All sources/destinations")
        with self.assertRaises(ValueError):
            policy.validate_rules([{"to":[{"ipBlock":{"cidr":"203.0.113.0/28"},"podSelector":{}}]}],"to")
