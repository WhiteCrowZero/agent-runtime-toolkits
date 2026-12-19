import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.collectors.harness_trace import interval_union
from agent_runtime_toolkits.collectors.process_tree import identity, sample_process_tree
from agent_runtime_toolkits.collectors.session import CollectionSession, summarize
from agent_runtime_toolkits.collectors.system import system_sample
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.config import load_harness_config


class CollectionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = RunArchive.create(self.root, "meter", [])

    def test_system_unavailable_and_real_zero_are_distinct(self):
        (self.root / "meminfo").write_text(
            "".join(
                f"{key}: 0 kB\n"
                for key in ("MemTotal", "MemAvailable", "MemFree", "SwapTotal", "SwapFree", "Cached")
            )
        )
        (self.root / "pressure").mkdir()
        (self.root / "pressure/memory").write_text("some avg10=0.00 avg60=0.00 avg300=0.00 total=123\n")
        sample = system_sample(self.root, self.root)
        self.assertEqual(sample["memory_pressure"]["some"]["total"], 123)
        self.assertEqual(sample["memory_bytes"]["SwapFree"], 0)
        self.assertIsNone(sample["cpu_pressure"])
        self.assertEqual(sample["unavailable"]["cpu_pressure"], "FileNotFoundError")
        self.assertIsNone(sample["temperature_millidegrees_c"])

    def test_missing_or_reused_pid(self):
        with patch("os.readlink", side_effect=PermissionError):
            self.assertEqual(identity(71, self.root)["pid_namespace_reason"], "PermissionError")
        from threading import Event

        with patch("psutil.Process") as factory:
            process = factory.return_value
            process.is_running.side_effect = [True, False, False]
            process.children.return_value = []
            process.cpu_times.return_value.user = 0
            process.cpu_times.return_value.system = 0
            path = self.root / "host"
            sample_process_tree(71, path, Event(), 1, instance_id="test")
        row = json.loads(path.read_bytes())
        self.assertEqual(row["processes"], [])
        self.assertEqual(row["skipped_processes"], 1)

    def test_exclude_teardown_and_flag_gaps_corruption(self):
        path = self.root / "observations"
        path.write_text(
            "".join(
                json.dumps(dict(t_mono_ns=stamp * 1000000, read_duration_ns=23)) + "\n" for stamp in (0, 1, 6, 11)
            )
            + "{"
        )
        issues = []
        report = summarize(path, issues, "host", 1, 0, 10_000_000)
        self.assertEqual(report["measured"], 3)
        self.assertEqual(report["tail_gap_ns"], 4_000_000)
        self.assertEqual(report["max_gap_ns"], 5_000_000)
        self.assertIn("host_sampling_gap", issues)
        self.assertIn("invalid_host_record", issues)

    def test_scope_and_overlap(self):
        def span(a, b):
            return dict(start_mono_ns=a, end_mono_ns=b, duration_ns=b - a)

        self.assertEqual(interval_union([span(11, 12), span(0, 7), span(5, 8), span(1, 2)]), 9)
        self.assertIsNone(interval_union([{"duration_ns": None}]))
        for mode in ("off", "basic", "standard", "diagnostic"):
            session = CollectionSession(self.archive, 100, mode, [], True)
            self.assertEqual(session.periodic, mode != "off")
            self.assertEqual(session.plugin, mode in ("standard", "diagnostic"))

    def test_standard_rates_do_not_slow_down_fast_counters_or_diagnostics(self):
        session = CollectionSession(self.archive, 200, "standard", [], True)
        self.assertTrue(session.light and session.detailed and session.plugin)
        self.assertEqual([session.interval_for(k) for k in ("host", "system", "light", "container")],
                         [2000, 2000, 200, 200])
        session = CollectionSession(self.archive, 50, "diagnostic", [], True)
        self.assertFalse(session.light)
        self.assertEqual(session.interval_for("host"), 50)
        self.assertEqual(session.interval_for("system"), 50)

    def test_reject_invalid_profile(self):
        root = Path(__file__).resolve().parents[1]
        cfg = self.root / "pi.toml"
        cfg.write_text(
            (root / "configs/harnesses/pi.toml")
            .read_text()
            .replace('collection_profile = "standard"', 'collection_profile = "magic"')
        )
        with self.assertRaises(ConfigError):
            load_harness_config(cfg)

    def test_missing_resource_stream_is_detected_after_seal(self):
        a = self.archive
        a.transition("preparing")
        a.transition("finalizing")
        for name in ("environment", "inputs", "config.resolved"):
            a.write_json(name + ".json", {})
        a.write_json("result.json", {"execution_status": "completed", "validation_status": "not_run"})
        a.write_bytes("collector.jsonl", b"")
        a.write_bytes("system.jsonl", b'{"seq":1}\n')
        a.seal(tuple(p.name for p in a.path.iterdir() if p.name != "manifest.json"))
        a.verify()
        self.assertNotIn("evidence_sha256", a._manifest())
        (a.path / "system.jsonl").unlink()
        with self.assertRaisesRegex(ArchiveError, "missing"):
            a.verify()
