import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_runtime_toolkits.collectors import scope
from agent_runtime_toolkits.harnesses.config import load_harness_config


class ResourceTests(unittest.TestCase):
    def test_config_separates_limits(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "pi.toml"
            text = Path("configs/harnesses/pi.toml").read_text()
            path.write_text(text + '\n[harness_cgroup]\nparent="/sys/fs/cgroup/test"\nmemory_mib=64\n')
            config = load_harness_config(path)
            self.assertEqual(config.resources.memory_mib, 1024)
            self.assertEqual(config.runtime_policy["harness_cgroup"]["memory_mib"], 64)
        for options in ({"parent": "/tmp"}, {"parent": "/sys/fs/cgroup", "memory_mib": False},
                        {"parent": "/sys/fs/cgroup", "unknown": 9}):
            with self.assertRaises(ValueError):
                scope.ResourceScope(options)

    def test_delegation_missing_does_not_fall_back(self):
        with self.assertRaises((OSError, ValueError)):
            scope.ResourceScope({"parent": "/sys/fs/cgroup/absent-art-test"}).wrap(["false"])
        self.assertEqual(scope.ResourceScope().wrap(["true"]), ["true"])

    def test_group_launch_and_measurement(self):
        with TemporaryDirectory() as tmp, patch.object(scope, "ROOT", Path(tmp)):
            parent = Path(tmp)
            (parent / "cgroup.controllers").touch()
            group = scope.ResourceScope(dict(parent=tmp, memory_mib=64, cpu_millis=500, swap_mib=0, pids_max=13))
            original = Path.mkdir

            def create(folder):
                original(folder)
                for name in scope.LIMITS.values():
                    (folder / name).write_text("max")
                (folder / "memory.current").write_text("0")
                (folder / "cpu.stat").write_text("usage_usec 1\n")

            with patch.object(Path, "mkdir", create):
                command = group.wrap(["printf", "%s", "a b; $HOME"])
            with subprocess.Popen(command, stdout=subprocess.PIPE) as child:
                self.assertEqual(child.communicate()[0], b"a b; $HOME")
                with self.assertRaises(ValueError):
                    group.verify(child.pid + 1)
                group.verify(child.pid)
            self.assertEqual(group.report["effective"], {"memory.max": "67108864", "cpu.max": "50000 100000",
                                                         "memory.swap.max": "0", "pids.max": "13"})
            (group.folder / "memory.events").write_text("oom_kill 1")
            group.close()
            self.assertEqual(group.report["oom_kill"], 1)
            self.assertIn("memory.peak", group.report["end"]["missing"])
            self.assertEqual(group.report["end"]["memory.current"], 0)
            self.assertIn("cleanup_errno", group.report)
