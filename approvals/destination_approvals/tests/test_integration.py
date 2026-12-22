"""End-to-end approval tests using actual Nautobot objects, tokens and REST routes.

No real firewall or AAP endpoint is contacted; the AAP deployment gate is
verified by consuming the same status API that automation would use.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from nautobot.extras.models import CustomField, CustomFieldChoice, Status, Tag
from nautobot.ipam.models import Namespace, Prefix
from nautobot.users.models import ObjectPermission, Token
from nautobot_firewall_models.models import AddressObject, PolicyRule, ServiceObject
from rest_framework.test import APIClient

from destination_approvals.models import Review


class ApprovalIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ct = ContentType.objects.get_for_model(PolicyRule)
        risk = CustomField.objects.create(key="risk_level", label="Risk level", type="select")
        risk.content_types.add(ct)
        for value in ("low", "medium", "high"):
            CustomFieldChoice.objects.create(custom_field=risk, value=value)

        active = Status.objects.get(name="Active")
        ns = Namespace.objects.create(name="Firewall-Lab")
        addr_ct = ContentType.objects.get_for_model(AddressObject)

        def address(name, cidr, owner=None):
            prefix = Prefix(namespace=ns, prefix=cidr, status=active)
            prefix.validated_save()
            obj = AddressObject.objects.create(name=name, prefix=prefix, status=active)
            if owner:
                tag, _ = Tag.objects.get_or_create(name=owner)
                tag.content_types.add(addr_ct)
                obj.tags.add(tag)
            return obj

        cls.source = address("CI Source", "192.0.2.0/28")
        cls.linux_dest = address("CI Linux", "198.51.100.0/28", "linux-team")
        cls.dba_dest = address("CI DBA", "203.0.113.0/28", "dba-team")
        cls.extra_linux = address("CI Linux 2", "198.51.100.16/28", "linux-team")
        cls.service = ServiceObject.objects.create(name="CI DB", port="5432", ip_protocol="TCP", status=active)
        cls.other_service = ServiceObject.objects.create(name="CI HTTPS", port="443", ip_protocol="TCP", status=active)
        cls.rule = PolicyRule(name="CI Linux and DBA", request_id="LAB-FLOW-CI-001",
                              action="allow", log=True, status=active)
        cls.rule.cf["risk_level"] = "medium"
        cls.rule.validated_save()
        cls.rule.source_addresses.add(cls.source)
        cls.rule.destination_addresses.add(cls.linux_dest, cls.dba_dest)
        cls.rule.destination_services.add(cls.service)
        cls.hidden_rule = PolicyRule.objects.create(name="Other rule", request_id="LAB-FLOW-CI-002",
                                                    action="allow", log=True, status=active)

        cls.users = {}
        cls.tokens = {}
        groups = {}
        for role, name in (("linux", "Linux Approvers"), ("dba", "DBA Approvers"),
                           ("network", "Network Approvers"), ("security", "Security Approvers")):
            groups[role] = Group.objects.create(name=name)
        for role in ("linux", "dba", "network", "security", "reader", "hidden", "aap"):
            user = get_user_model().objects.create_user(username=f"ci-{role}", password=None)
            if role in groups:
                user.groups.add(groups[role])
            if role == "hidden":
                user.groups.add(groups["linux"])  # role alone must not grant View.
            cls.users[role] = user
            cls.tokens[role] = Token.objects.create(user=user, write_enabled=role != "aap").key
        cls.linux_read_only = Token.objects.create(user=cls.users["linux"], write_enabled=False).key

        # Real Object Permissions, not superusers or force_authenticate. Team
        # constraints mirror the lab: owners can see their destination, risk
        # approvers can see the risk class, AAP sees the one requested rule.
        for role, constraint in (
            ("linux", {"destination_addresses__tags__name": "linux-team"}),
            ("dba", {"destination_addresses__tags__name": "dba-team"}),
            ("network", {"_custom_field_data__risk_level": "medium"}),
            ("security", {"_custom_field_data__risk_level": "high"}),
            ("reader", {"pk": str(cls.rule.pk)}),
            ("aap", {"pk": str(cls.rule.pk)}),
        ):
            perm = ObjectPermission.objects.create(name=f"CI {role} view", actions=["view"], constraints=constraint)
            perm.object_types.add(ct)
            # Assign the User directly; role membership is independently required by the app.
            perm.users.add(cls.users[role])

    def api(self, role=None, token=None):
        client = APIClient()
        if token or role:
            client.credentials(HTTP_AUTHORIZATION=f"Token {token or self.tokens[role]}")
        return client

    def path(self, action, rule=None):
        return f"/api/plugins/destination-approvals/rules/{(rule or self.rule).pk}/{action}/"

    def assert_response(self, response, code):
        self.assertEqual(response.status_code, code, getattr(response, "data", None))
        return response.json()

    def status(self, role="aap"):
        return self.assert_response(self.api(role).get(self.path("approval-status")), 200)

    def submit(self, role="linux", code=200, **overrides):
        state = self.status(role)
        payload = {"expected_review_id": state["active_review_id"], "snapshot_hash": state["snapshot_hash"]}
        payload.update(overrides)
        return self.assert_response(self.api(role).post(self.path("submit"), payload, format="json"), code)

    def decide(self, role, team, review_id, action="approve", code=200, **overrides):
        payload = {"review_id": review_id, "team": team, "action": action}
        payload.update(overrides)
        return self.assert_response(self.api(role).post(self.path("decision"), payload, format="json"), code)

    def change_risk(self, level):
        self.rule.refresh_from_db()
        self.rule.cf["risk_level"] = level
        self.rule.validated_save()

    def approve_medium(self):
        rev = self.submit()["active_review_id"]
        self.decide("linux", "linux-team", rev)
        self.decide("dba", "dba-team", rev)
        self.decide("network", "risk:medium", rev)
        return rev

    def assert_gate(self, ready):
        state = self.status()
        self.assertIs(state["deployment_ready"], ready)
        self.assertEqual(state.get("approved_snapshot") is not None, ready)
        self.assertEqual(state.get("review_id") is not None, ready)
        return state

    def test_medium_approval_gate_and_actor_audit(self):
        self.assert_gate(False)
        rev = self.submit()["active_review_id"]
        self.assert_gate(False)
        self.decide("linux", "linux-team", rev, comment="CI Linux decision")
        self.decide("dba", "dba-team", rev)
        self.assert_gate(False)
        self.decide("network", "risk:medium", rev)
        result = self.assert_gate(True)
        self.assertEqual(result["review_id"], rev)
        self.assertEqual(result["approved_snapshot"]["risk_level"], "medium")
        saved = Review.objects.get(pk=rev)
        decision = saved.decisions["linux-team"]
        self.assertEqual(decision["by"], "ci-linux")
        self.assertEqual(decision["user_id"], str(self.users["linux"].pk))
        self.assertEqual(decision["channel"], "api")
        self.assertEqual(decision["comment"], "CI Linux decision")

    def test_rbac_write_token_scope_and_object_permissions(self):
        rev = self.submit()["active_review_id"]
        payload = {"review_id": rev, "team": "linux-team", "action": "approve"}
        self.assertIn(self.api().get(self.path("approval-status")).status_code, (401, 403))
        self.assert_response(self.api("hidden").get(self.path("approval-status")), 404)
        self.assert_response(self.api("linux").get(self.path("approval-status", self.hidden_rule)), 404)
        self.assert_response(self.api("hidden").post(self.path("decision"), payload, format="json"), 404)
        self.assert_response(self.api(token=self.linux_read_only).post(self.path("decision"), payload, format="json"), 403)
        self.assert_response(self.api("aap").post(self.path("decision"), payload, format="json"), 403)
        self.assert_response(self.api("reader").post(self.path("decision"), payload, format="json"), 403)
        self.decide("dba", "linux-team", rev, code=403)
        self.decide("linux", "linux-team", rev, code=400, by="ci-network")
        self.assertFalse(Review.objects.get(pk=rev).decisions)
        self.assertNotIn("current_snapshot", self.status("reader"))
        self.assert_gate(False)

    def test_risk_change_retains_only_destination_approvals(self):
        old = self.approve_medium()
        self.assert_gate(True)
        self.change_risk("high")
        self.assert_gate(False)
        new = self.submit()["active_review_id"]
        self.assertNotEqual(old, new)
        state = self.status("security")
        self.assertCountEqual(state["retained_approvals"], ["linux-team", "dba-team"])
        self.assertEqual(state["my_pending_approvals"], ["risk:high"])
        self.assertEqual(state["pending_approvals"], ["risk:high"])
        self.assert_response(self.api("network").get(self.path("approval-status")), 404)
        self.decide("security", "risk:high", new)
        self.assert_gate(True)
        self.assertEqual(Review.objects.get(pk=old).state, "superseded")

    def test_destination_and_service_delta(self):
        self.approve_medium()
        self.rule.destination_addresses.add(self.extra_linux)
        self.assert_gate(False)
        state = self.submit()
        self.assertEqual(state["retained_approvals"], ["dba-team"])
        self.assertCountEqual(state["pending_approvals"], ["linux-team", "risk:medium"])
        rev = state["active_review_id"]
        self.decide("linux", "linux-team", rev)
        self.decide("network", "risk:medium", rev)
        self.assert_gate(True)
        self.rule.destination_services.set([self.other_service])
        self.assert_gate(False)
        state = self.submit()
        self.assertEqual(state["retained_approvals"], [])
        self.assertCountEqual(state["pending_approvals"], ["linux-team", "dba-team", "risk:medium"])

    def test_stale_review_duplicate_and_conflicting_submit(self):
        self.submit(code=409, snapshot_hash="0" * 64)
        self.assertFalse(Review.objects.filter(rule_id=self.rule.pk).exists())
        rev = self.submit()["active_review_id"]
        self.submit(code=409)
        self.decide("linux", "linux-team", rev)
        self.decide("linux", "linux-team", rev, code=409)
        self.change_risk("high")
        self.decide("dba", "dba-team", rev, code=409)
        new = self.submit()["active_review_id"]
        self.decide("security", "risk:high", rev, code=409)
        self.assertNotEqual(new, rev)
        self.assert_gate(False)

    def test_denial_blocks_and_is_not_carried(self):
        rev = self.submit()["active_review_id"]
        self.decide("linux", "linux-team", rev)
        self.decide("dba", "dba-team", rev, action="deny")
        self.assertEqual(self.assert_gate(False)["state"], "denied")
        self.decide("network", "risk:medium", rev, code=409)
        result = self.submit()
        self.assertEqual(result["retained_approvals"], ["linux-team"])
        self.assertCountEqual(result["pending_approvals"], ["dba-team", "risk:medium"])

    def test_missing_risk_and_group_fail_closed(self):
        self.change_risk(None)
        self.assertEqual(self.assert_gate(False)["state"], "blocked")
        self.change_risk("medium")
        Group.objects.get(name="Network Approvers").delete()
        self.assertEqual(self.assert_gate(False)["state"], "blocked")
        self.assertFalse(Review.objects.filter(rule_id=self.rule.pk).exists())

    def test_low_risk_and_gui_api_share_review(self):
        self.change_risk("low")
        rev = self.submit()["active_review_id"]
        self.client.force_login(self.users["linux"])
        gui_url = reverse("plugins:destination_approvals:detail", kwargs={"pk": self.rule.pk})
        response = self.client.post(gui_url, {"action": "approve", "team": "linux-team", "review": rev})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Review.objects.get(pk=rev).decisions["linux-team"]["channel"], "gui")
        self.assert_gate(False)
        self.decide("dba", "dba-team", rev)
        self.assert_gate(True)
