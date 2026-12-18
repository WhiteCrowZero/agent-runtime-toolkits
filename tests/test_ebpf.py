import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.harness_layout import verify_ebpf
from agent_runtime_toolkits.archive.store import ArchiveError
from agent_runtime_toolkits.collectors.ebpf import KernelMonitor, _target, validate_event


class KernelMonitorTests(unittest.TestCase):
    def test_optional(self):
        self.assertEqual(KernelMonitor(False).report["status"], "disabled")
        for name, status in [("", "disabled"), ("/missing/art-ebpf", "unavailable")]:
            with patch.dict(os.environ, ART_EBPF_HELPER=name):
                monitor = KernelMonitor(True)
                monitor.start(1, {})
                monitor.request_stop()
                monitor.finish(None)
                self.assertEqual(monitor.report["status"], status)
        with self.assertRaises(ValueError):
            _target(dict(pid=1, group="/foo", runner_daemon_kernel="different_boot"))

    @unittest.skipUnless(sys.platform == "linux", "Linux helper protocol")
    def test_reader(self):
        rows = [dict(kind=kind, pid=10, tid=12, scope="host", t_mono_ns=20)
                for kind in ("fork", "exec", "oom", "memcg_reclaim", "direct_reclaim", "exit", "wait")]
        for row in rows[3:5]:
            row.update(pages=4, duration_ns=8)
        for row in rows[5:]:
            row.update(wait_count=5, wait_ns=100, wait_max_ns=30)
        for lost, status in [(0, "complete"), (1, "partial")]:
            with self.subTest(lost=lost), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                helper = folder / "fixture"
                footer = dict(end=30, lost=lost, rows=len(rows), reader_cpu_us=1, reader_peak_rss_bytes=64)
                helper.write_text(
                    f"#!{sys.executable}\nimport sys\n"
                    "print('{\"ready\":10,\"probes\":11}', flush=True)\nsys.stdin.read()\n"
                    + "".join(f"print({json.dumps(row)!r})\n" for row in [*rows, footer])
                )
                helper.chmod(0o700)
                monitor = KernelMonitor(True)
                with patch.dict(os.environ, ART_EBPF_HELPER=str(helper)), patch(
                    "agent_runtime_toolkits.collectors.ebpf._target", return_value=123
                ):
                    monitor.start(os.getpid(), {"pid": 100})
                    monitor.request_stop()
                    monitor.finish(folder)
                self.assertEqual(monitor.report["status"], status, monitor.report)
                self.assertEqual(monitor.report["lost"], lost)
                self.assertIsNone(monitor.process)
                path = folder / "resources/ebpf.jsonl"
                self.assertEqual(list(map(json.loads, path.read_text().splitlines())), rows)
                verify_ebpf(folder, monitor.report)
                if not lost:
                    path.write_text("")
                    with self.assertRaises(ArchiveError):
                        verify_ebpf(folder, monitor.report)

    def test_missing_counters(self):
        for kind in ("exit", "wait", "direct_reclaim", "memcg_reclaim"):
            with self.assertRaises(KeyError):
                validate_event(dict(scope="container", kind=kind, pid=1, tid=1, t_mono_ns=100))
