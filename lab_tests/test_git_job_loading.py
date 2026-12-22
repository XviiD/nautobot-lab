"""Regression: Nautobot imports every Python module beneath <slug>.jobs."""
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase
from nautobot.apps.jobs import Job
from nautobot.core.utils.module_loading import import_modules_privately
from nautobot.extras.registry import registry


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
                    "ImportFirewallObjects", "ReadSparkFirmware", "SparkFirmwareHook", "ImportLoadBalancerLab",
                })
                self.assertTrue(all(issubclass(cls, Job) for cls in registered.values()))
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
