"""Regression: Nautobot imports every Python module beneath <slug>.jobs."""
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase, TestCase
from nautobot.apps.jobs import Job
from nautobot.core.utils.module_loading import import_modules_privately
from nautobot.extras.registry import registry
from nautobot.extras.models import Job as JobModel, JobQueue
from nautobot.extras.utils import refresh_job_model_from_job_class


class GitJobLoadingTests(SimpleTestCase):
    def test_real_private_git_loader_does_not_import_test_modules(self):
        repo = Path(__file__).resolve().parents[1]
        slug = "lb_lab_git_loader_regression"
        # Test code must live outside jobs/, where Nautobot recursively
        # discovers Python packages and job source files.
        self.assertFalse((repo / "jobs" / "tests" / "test_load_balancer_lab.py").exists())

        with TemporaryDirectory() as temp_dir:
            checkout = Path(temp_dir) / slug
            checkout.mkdir()
            shutil.copyfile(repo / "__init__.py", checkout / "__init__.py")
            for folder in ("jobs", "data", "lab_tests"):
                shutil.copytree(repo / folder, checkout / folder, ignore=shutil.ignore_patterns("__pycache__"))
            try:
                import_modules_privately(temp_dir, module_path=[slug, "jobs"], ignore_import_errors=False)
                registered = {path: cls for path, cls in registry["jobs"].items() if path.startswith(f"{slug}.")}
                self.assertEqual({cls.__name__ for cls in registered.values()}, {
                    "ImportFirewallObjects", "ReadSparkFirmware", "SparkFirmwareHook", "ImportLoadBalancerLab", "ImportVPNLab", "ImportKubernetesLab", "ImportWafLab",
                })
                self.assertTrue(all(issubclass(cls, Job) for cls in registered.values()))
                for cls in registered.values():
                    self.assertIsInstance(cls.grouping, str)
                    self.assertIsInstance(cls.name, str)
                load_balancer = next(cls for cls in registered.values() if cls.__name__ == "ImportLoadBalancerLab")
                self.assertEqual(load_balancer.grouping, "Load Balancer Lab")
                self.assertFalse(any(mod.startswith(f"{slug}.lab_tests.") for mod in sys.modules))
                # Reload in the same process, as a second Git sync does.
                for path in registered:
                    registry["jobs"].pop(path, None)
                import_modules_privately(temp_dir, module_path=[slug, "jobs"], ignore_import_errors=False)
                self.assertEqual({path for path in registry["jobs"] if path.startswith(f"{slug}.")}, set(registered))
            finally:
                for path in list(registry["jobs"]):
                    if path.startswith(f"{slug}."):
                        registry["jobs"].pop(path, None)
                for mod in list(sys.modules):
                    if mod == slug or mod.startswith(f"{slug}."):
                        sys.modules.pop(mod, None)


class GitJobRegistrationTests(TestCase):
    def test_metadata_refresh_creates_and_updates_real_job_record(self):
        # Exercise the actual metadata persistence function used by
        # refresh_git_jobs(), with a class imported under a Git repository slug.
        repo = Path(__file__).resolve().parents[1]
        slug = "lb_lab_git_metadata_regression"
        with TemporaryDirectory() as temp_dir:
            checkout = Path(temp_dir) / slug
            checkout.mkdir()
            shutil.copyfile(repo / "__init__.py", checkout / "__init__.py")
            shutil.copytree(repo / "jobs", checkout / "jobs", ignore=shutil.ignore_patterns("__pycache__"))
            try:
                import_modules_privately(temp_dir, module_path=[slug, "jobs"], ignore_import_errors=False)
                job_class = registry["jobs"][f"{slug}.jobs.load_balancer_lab.ImportLoadBalancerLab"]
                self.assertEqual(job_class.grouping, "Load Balancer Lab")
                record, created = refresh_job_model_from_job_class(JobModel, job_class, JobQueue)
                self.assertIsNotNone(record)
                self.assertTrue(created)
                self.assertTrue(record.installed)
                self.assertEqual(record.grouping, "Load Balancer Lab")
                self.assertTrue(record.name.startswith("Import load balancer lab from Git"))
                updated, created = refresh_job_model_from_job_class(JobModel, job_class, JobQueue)
                self.assertFalse(created)
                self.assertEqual(updated.pk, record.pk)
                vpn_job = registry["jobs"][f"{slug}.jobs.vpn_lab.ImportVPNLab"]
                self.assertEqual(vpn_job.grouping, "VPN Lab")
                vpn_record, created = refresh_job_model_from_job_class(JobModel, vpn_job, JobQueue)
                self.assertTrue(created)
                self.assertTrue(vpn_record.installed)
                self.assertTrue(vpn_record.name.startswith("Import VPN lab from Git"))
                k8s_job = registry["jobs"][f"{slug}.jobs.kubernetes_lab.ImportKubernetesLab"]
                self.assertEqual(k8s_job.grouping, "Kubernetes Lab")
                k8s_record, created = refresh_job_model_from_job_class(JobModel, k8s_job, JobQueue)
                self.assertTrue(created)
                self.assertTrue(k8s_record.installed)
                self.assertTrue(k8s_record.name.startswith("Import Kubernetes lab from Git"))
                waf_job = registry["jobs"][f"{slug}.jobs.waf_lab.ImportWafLab"]
                self.assertEqual(waf_job.grouping, "WAF Lab")
                waf_record, created = refresh_job_model_from_job_class(JobModel, waf_job, JobQueue)
                self.assertTrue(created)
                self.assertTrue(waf_record.installed)
                self.assertTrue(waf_record.name.startswith("Import WAF lab from Git"))
            finally:
                for path in list(registry["jobs"]):
                    if path.startswith(f"{slug}."):
                        registry["jobs"].pop(path, None)
                for mod in list(sys.modules):
                    if mod == slug or mod.startswith(f"{slug}."):
                        sys.modules.pop(mod, None)
