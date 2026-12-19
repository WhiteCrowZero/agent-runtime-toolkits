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

    def test_transient_parent(self):
        with patch.dict("os.environ", ART_CGROUP_PARENT="/sys/fs/cgroup/test"):
            config = load_harness_config(Path("configs/harnesses/pi.toml"))
            self.assertEqual(config.harness_cgroup, {"parent": "/sys/fs/cgroup/test"})
            with TemporaryDirectory() as tmp:
                path = Path(tmp)/"pi.toml"
                path.write_text(Path("configs/harnesses/pi.toml").read_text() +
                                '\n[harness_cgroup]\nparent="/sys/fs/cgroup/explicit"\n')
                self.assertEqual(load_harness_config(path).harness_cgroup["parent"], "/sys/fs/cgroup/explicit")

    def test_kernel_limits_membership_and_cleanup(self):
        import os
        import sys
        if "ART_CGROUP_PARENT" not in os.environ:
            self.skipTest("requires scripts/with_cgroup.sh")
        group = scope.ResourceScope(dict(parent=os.environ["ART_CGROUP_PARENT"], memory_mib=64,
                                         swap_mib=0, cpu_millis=500, pids_max=16))
        try:
            command = group.wrap([sys.executable, "-c",
                                  "import sys; print('ready',flush=True); sys.stdin.readline(); bytearray(96*1024**2)"])
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
                try:
                    group.await_join(child)
                    self.assertEqual(child.stdout.readline(), b"ready\n")
                    group.verify(child.pid)
                    self.assertNotIn(str(os.getpid()), (group.folder/"cgroup.procs").read_text().split())
                finally:
                    child.communicate(b"go\n", timeout=10)
            self.assertEqual(child.returncode, -9)
        finally:
            group.close()
        self.assertEqual(group.report["oom_kill"], 1)
        self.assertGreater(group.report["end"]["cpu.stat"]["usage_usec"], 0)
        self.assertNotIn("cleanup_errno", group.report)
        self.assertFalse(Path(group.report["path"]).exists())

    def test_waits_for_membership_before_observing(self):
        from unittest.mock import Mock
        proc = Mock(pid=45)
        proc.poll.return_value = None
        group = scope.ResourceScope()
        with TemporaryDirectory() as tmp:
            group.folder = Path(tmp)
            members = group.folder / "cgroup.procs"
            members.write_text("145\n")
            with self.assertRaisesRegex(ValueError, "before sampling"):
                group.await_join(proc, timeout=0)
            with patch.object(scope.time, "sleep", side_effect=lambda _: members.write_text("45\n")):
                group.await_join(proc)
            self.assertIn("joined_mono_ns", group.report)
            self.assertFalse(group.report["verified"])
            members.write_text("145\n")
            with self.assertRaisesRegex(ValueError, "did not enter"):
                group.verify(proc.pid)
