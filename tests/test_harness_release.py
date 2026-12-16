"""Exercise the real release gate and archive with no Docker or external model."""
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from agent_runtime_toolkits import harness_runner as runner, executor
from agent_runtime_toolkits.collectors import harness_session
from agent_runtime_toolkits.runtimes import environment
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.mini_swe_agent import MiniSweAgentAdapter
from agent_runtime_toolkits.runtimes.docker import DockerError, Image

ROOT = Path(__file__).resolve().parents[1]
ID = "a" * 64
LIMITS = {"cpu.max": "100000 100000", "memory.max": "1073741824", "memory.swap.max": "0", "pids.max": "128"}


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.cfg = self.root / "configs/harnesses/mini-swe-agent.toml"
        self.cfg.parent.mkdir(parents=True)
        self.cfg.write_bytes((ROOT / "configs/harnesses/mini-swe-agent.toml").read_bytes())
        (self.root / ".env").write_text("MODEL_API_KEY_ENV=DUMMY\nDUMMY=fixture-only\n"
                                       "MODEL_PROTOCOL=openai\nMODEL_NAME=test-only\nMODEL_BASE_URL=http://127.0.0.1:1/v1\n")
        self.stack.enter_context(patch.object(MiniSweAgentAdapter, "inspect_source",
                                              return_value=HarnessSource(self.root, "test", self.cfg)))

    def execute(self, *, limits=LIMITS, pid=123, labels=(ID,), fallback=False, expired=False, early_exit=False,
                broken=False, wrong_count=False, timeout_after_release=False, missing=None, bad_end=False):
        process = MagicMock(spec=subprocess.Popen)
        process.pid = 123456
        process.poll.side_effect = [None, 0 if early_exit else None, None if timeout_after_release else 0, 0]
        process.wait.return_value = 0
        process.returncode = 0
        snapshot = {"t_mono_ns": 1, "t_utc_ns": 1, "processes": [],
                    "files": {name: {"availability": "ok", "text": "0"}
                              for name in ("cpu.stat", "memory.current", "memory.events", "pids.current")}}
        if missing:
            del snapshot["files"][missing]
        metadata = {"container_id": ID, "pid": 123,
                    "limits": {k: {"text": v, "availability": "ok"} for k, v in limits.items()}}
        monitor = MagicMock(issues=[])
        monitor.stop.return_value = []
        states = iter([123, pid, pid, pid])

        def sample(image, container, target, directory, *args, **kwargs):
            if fallback:
                raise DockerError("no sampler")
            control = Path(directory)
            (control / "sampler-ready").touch()
            (control / "samples.raw.jsonl").write_text(json.dumps(snapshot) + "\n")
            (control / "container.json").write_text(json.dumps(metadata))
            receipt = {"stop_reason": "stop_requested", "samples": 2 if wrong_count else 1}
            (control / "sampler-receipt.json").write_text(json.dumps(receipt))
            return "b" * 64

        def read(*args, **kwargs):
            if broken:
                raise DockerError("no baseline")
            if bad_end and kwargs.get("harness_boundary") == "end":
                return {**snapshot, "files": {**snapshot["files"], "memory.current": {"availability": "missing"}}}
            return {**snapshot, "container": metadata}

        timer = MagicMock(wraps=__import__("time"))
        timer.monotonic.side_effect = [0, 0, 200 if expired else 1] + [200 if timeout_after_release else 1] * 20
        with patch.multiple(executor, StartWatch=MagicMock(), docker_info=lambda: {"daemon_id": "fixture", "cgroup_version": "2"},
                            local_image=lambda *a: Image("sha256:" + ID, "linux", "amd64", ()),
                            discover=lambda: {}, time=timer), \
                patch.multiple(environment, docker=MagicMock(return_value="\n".join(labels)),
                               container_state=lambda *a: {"Pid": next(states, pid), "Running": True}), \
                patch.multiple(harness_session, docker=MagicMock(), container_state=lambda *a: {"Pid": pid},
                               DockerExecMonitor=lambda *a: monitor, start_sampler=sample, read_namespace=read,
                               sample_process_tree=lambda *a, **kw: None), \
                patch.object(subprocess, "Popen", return_value=process), patch.object(executor.os, "killpg"):
            outcome = runner.run_harness(self.cfg, self.root / "runs")
        archive = RunArchive.open(self.root / "runs", outcome["reference"])
        archive.verify()
        result = outcome["result"]
        marker = self.root / ".runtime/harnesses/mini-swe-agent" / archive.run_id / "collection-ready"
        self.assertEqual(result["released"], marker.exists())
        return result

    def test_fail_closed(self):
        for field in LIMITS:
            for value in (None, "1"):
                limits = LIMITS.copy()
                if value is None:
                    del limits[field]
                else:
                    limits[field] = value
                with self.subTest(field=field, value=value):
                    self.assertFalse(self.execute(limits=limits)["released"])
        for options in (dict(pid=77), dict(labels=(ID, "b"*64)), dict(fallback=True, broken=True),
                        dict(expired=True), dict(early_exit=True)):
            with self.subTest(options=options):
                result = self.execute(**options)
                self.assertFalse(result["released"])
                self.assertNotEqual(result["execution_status"], "completed")

    def test_release_and_independent_fallback(self):
        for fallback in (False, True):
            result = self.execute(fallback=fallback)
            self.assertTrue(result["released"])
            self.assertTrue(result["coverage"]["limits_verified"])
            self.assertEqual(result["coverage"]["cgroup_start_source"],
                             "on_demand" if fallback else "first_periodic_sample")
            if fallback:
                self.assertEqual(result["collection_status"], "partial")

    def test_missing_boundary_counters(self):
        for field in ("cpu.stat", "memory.current", "memory.events", "pids.current"):
            with self.subTest(field=field):
                result = self.execute(missing=field)
                self.assertFalse(result["released"])
                self.assertEqual(result["collection_status"], "partial")
        result = self.execute(bad_end=True)
        self.assertTrue(result["released"])
        self.assertEqual(result["collection_status"], "partial")
        self.assertEqual(result["coverage"]["cgroup_end_source"], "last_periodic_sample")
        self.assertTrue(any("memory.current" in error for error in result["errors"]))

    def test_receipt_does_not_override_disk_evidence(self):
        result = self.execute(wrong_count=True)
        self.assertIn("sampler_record_count_mismatch", result["coverage"]["trace"]["issues"])
        self.assertEqual(result["coverage"]["measurement_sample_count"], 1)
        self.assertEqual(result["collection_status"], "partial")

    def test_render_failure_is_redacted_and_sealed(self):
        with patch.object(MiniSweAgentAdapter, "render_config", side_effect=ValueError("fixture-only")):
            result = self.execute()
        self.assertFalse(result["launched"])
        self.assertEqual(result["execution_status"], "launch_error")
        self.assertEqual(result["errors"], ["[REDACTED]"])

    def test_stopped_reader_retains_partial_evidence(self):
        with patch.object(harness_session.HarnessSession, "_stop_sampler", side_effect=DockerError("stopped")):
            result = self.execute()
        self.assertEqual(result["collection_status"], "partial")
        self.assertIn("layout_retained_live_files", result["coverage"]["trace"]["issues"])
        self.assertTrue(any("stopped" in error for error in result["errors"]))

    def test_cancel_before_release(self):
        with patch.object(harness_session.HarnessSession, "attach", side_effect=KeyboardInterrupt):
            result = self.execute()
        self.assertFalse(result["released"])
        self.assertEqual(result["execution_status"], "cancelled")

    def test_timeout_preserves_partial_submission_and_primary_error(self):
        def save(container, archive):
            self.assertEqual(container, ID)
            archive.write_bytes("submission/model.patch", b"partial")

        task = replace(runner.plan_single(self.cfg), save_submission=save)
        with patch.object(runner, "plan_single", return_value=task), \
                patch.object(environment.EnvironmentRequest, "cleanup", side_effect=DockerError("cleanup")) as cleanup:
            result = self.execute(timeout_after_release=True)
        cleanup.assert_called_once()
        self.assertTrue(result["released"])
        self.assertEqual(result["execution_status"], "timeout")
        self.assertEqual(result["submission_status"], "saved")
        self.assertIn("deadline", result["errors"][0])
        self.assertIn("cleanup", result["errors"])

    def test_export_failure_does_not_skip_cleanup(self):
        export = MagicMock(side_effect=DockerError("export failed"))
        task = replace(runner.plan_single(self.cfg), save_submission=export)
        with patch.object(runner, "plan_single", return_value=task), \
                patch.object(environment.EnvironmentRequest, "cleanup") as cleanup:
            result = self.execute()
        export.assert_called_once()
        cleanup.assert_called_once()
        self.assertEqual(result["execution_status"], "completed")
        self.assertEqual(result["submission_status"], "error")
        self.assertIn("export failed", result["errors"][0])

    def test_measurement_window_skips_teardown(self):
        samples = self.root / "raw"
        row = {"files": {name: {"availability": "ok", "text": "0"}
                         for name in ("cpu.stat", "memory.current", "memory.events", "pids.current")}}
        samples.write_text("".join(json.dumps({**row, "t_mono_ns": t, "t_utc_ns": 100 + t}) + "\n"
                                   for t in (1, 8, 50)))
        issues = []
        self.assertEqual(harness_session._periodic(samples, issues, 109), (3, 2, 3, 7))
        self.assertFalse(issues)
