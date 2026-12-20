"""Deployment checks run before a batch can start or access model credentials."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import time
from threading import Event
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.harness_layout import VERSION, verify_group
from agent_runtime_toolkits.archive.store import ArchiveError
from agent_runtime_toolkits.cli import _parser
from agent_runtime_toolkits.collectors import scope
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.edge import delegation, runner


class EdgeScope(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "batch"
        self.argv = ["edge", "--harness", "all", "--workload", "all", "--output", str(self.output)]
        self.args = _parser().parse_args(self.argv)
        self.enterContext(patch.dict(os.environ, ART_CGROUP_PARENT=""))
        self.enterContext(redirect_stdout(io.StringIO()))

    @patch.object(delegation.subprocess, "run")
    def test_default_delegates_once_and_propagates_failure(self, run):
        run.return_value.returncode = 125
        with patch.dict(os.environ, DISPLAY=":90", XAUTHORITY="/x auth"):
            with patch("sys.stderr", io.StringIO()):
                self.assertEqual(runner.main(self.args, self.argv), 125)
        command = run.call_args.args[0]
        self.assertIn("DISPLAY=:90", command)
        self.assertIn("XAUTHORITY=/x auth", command)
        self.assertEqual(command[command.index(sys.executable):], [sys.executable, "-m", "agent_runtime_toolkits", *self.argv])
        self.assertFalse(self.output.exists())

    @patch.object(runner, "load_model")
    def test_no_live_diagnostics_or_fallback(self, model):
        self.args.live = True
        for diagnostic, parent in [(True, ""), (False, ""), (False, "/tmp"), (False, "/sys/fs/cgroup/missing-art")]:
            self.args.diagnostic_root_pid = diagnostic
            with patch.dict(os.environ, ART_CGROUP_PARENT=parent), self.assertRaises(ConfigError):
                runner.main(self.args)
        model.assert_not_called()
        self.assertFalse(self.output.exists())

    @patch.object(runner, "run")
    def test_predelegated_plan_requires_controllers(self, run):
        with patch.object(scope, "ROOT", self.root), patch.dict(os.environ, ART_CGROUP_PARENT=str(self.root)):
            controllers = self.root / "cgroup.subtree_control"
            controllers.write_text("memory")
            with self.assertRaises(ConfigError):
                runner.main(self.args)
            self.assertFalse(self.output.exists())
            controllers.write_text("memory cpu")
            run.return_value = dict(ok=True)
            self.assertEqual(runner.main(self.args), 0)
        self.assertEqual(run.call_count, 24)
        plan = json.loads((self.output / "plan.json").read_bytes())
        self.assertEqual((plan["scope"], plan["layout_version"]), ("cgroup_v2", VERSION))

    def test_both_roles_require_distinct_verified_groups_and_final_counters(self):
        options = {"parent": "/sys/fs/cgroup/test"}
        for role in ("workload", "harness"):
            point = {"memory.current": 10, "cpu.stat": {"usage_usec": 100}}
            receipt = dict(role=role, scope="cgroup_v2", requested=options, verified=True,
                           path=options["parent"] + "/art-" + role + "-1", effective={}, joined_mono_ns=2,
                           start=dict(point, t_mono_ns=1), end=dict(point, t_mono_ns=3), oom_kill=None, exit_code=0)
            verify_group(receipt, role, options, "cgroup_v2")
            for change in [dict(path=options["parent"] + "/art-other"), dict(verified=False),
                           dict(cleanup_errno=16), dict(joined_mono_ns=4),
                           dict(end={**receipt["end"], "cpu.stat": {"usage_usec": 99}})]:
                with self.assertRaises(ArchiveError):
                    verify_group(receipt | change, role, options, "cgroup_v2")


class ComponentSampling(unittest.TestCase):
    def test_simultaneous_windows_and_process_details(self):
        # Fixture controller files supply distinct counters. PID observations use real /proc.
        from agent_runtime_toolkits.edge.collection import Capture
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for profile in ("standard", "light"):
                with self.subTest(profile=profile):
                    capture = Capture(root, profile, "pi", profile, tmp)
                    work, host = capture.workload, capture.session.sources
                    reads = {b"123": Event(), b"456": Event()}
                    read = os.pread

                    def observe(*args):
                        data = read(*args)
                        if data in reads:
                            reads[data].set()
                        return data

                    with patch("os.pread", observe):
                        for session, role, value in ((work, "workload", 123), (host, "harness", 456)):
                            folder = capture.path / role
                            folder.mkdir()
                            (folder / "memory.current").write_text(str(value))
                            (folder / "cpu.stat").write_text(f"usage_usec {value}\n")
                            if session is work:
                                work.start_processes(os.getpid(), folder, "pi", capture.resources / "workload.jsonl",
                                                     capture.resources / "workload-host-samples.jsonl", workload=True)
                            else:
                                capture.session.start_host(os.getpid(), folder)
                        try:
                            for event in reads.values():
                                self.assertTrue(event.wait(3))
                            deadline = time.monotonic() + 3
                            for session in (work, host):
                                for source, (path, _) in session.workers.items():
                                    if source != "light":
                                        while not path.exists() or not path.stat().st_size:
                                            self.assertLess(time.monotonic(), deadline)
                                            time.sleep(.01)
                        finally:
                            capture.session.finish()
                            work.finish()
                    summary = host.report(None, {}, None, host.end_ns, None, None, workload=work)
                    receipts = {r["source"]: r for r in map(json.loads, (capture.path / "collector.jsonl").read_text().splitlines())}
                    self.assertIn("plugin", summary["required"])
                    self.assertEqual(set(receipts), set(summary["required"]) - {"plugin"})
                    self.assertEqual(receipts["light"]["sampled_peak_bytes"], 456)
                    self.assertEqual(receipts["workload"]["sampled_peak_bytes"], 123)
                    for fast, detail in (("light", "host"), ("workload", "workload_host")):
                        self.assertEqual(receipts[fast]["scope"], "cgroup_v2")
                        if profile == "light":
                            self.assertNotIn(detail, receipts)
                            continue
                        self.assertEqual(receipts[detail]["requested_interval_ms"], 2000)
                        for key in ("window_start_ns", "window_end_ns"):
                            self.assertEqual(receipts[fast][key], receipts[detail][key])
                        for key in ("rss_bytes", "pss_bytes", "uss_bytes"):
                            self.assertGreater(receipts[detail]["process_fields"]["fields"][key]["valid"], 0)
                    self.assertFalse(capture.session.issues)
