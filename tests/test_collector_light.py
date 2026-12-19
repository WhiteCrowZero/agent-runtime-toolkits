import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.harness_session import HarnessSession
from agent_runtime_toolkits.collectors.light import summarize_light


class LightTests(unittest.TestCase):
    def test_no_docker_no_plugin_no_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = RunArchive.create(Path(tmp), "meter", [])
            session = HarnessSession(archive, "pi", Path(tmp), None, 10, [], "light", True)
            session.start_host(os.getpid())
            time.sleep(.08)
            session.finish()
            sources = session.sources
            self.assertFalse(sources.detailed or sources.plugin or sources.periodic)
            self.assertEqual(list(sources.workers), ["light"])
            report = sources.report(None, None, None, time.monotonic_ns(), None, None)
            self.assertEqual(report["required"], ["light"])
            receipt = json.loads((archive.path / "collector.jsonl").read_text())
            self.assertEqual(receipt["scope_identity"][:2], ["root_pid", os.getpid()])
            self.assertGreater(receipt["measured"], 1)
            self.assertGreater(receipt["collector_cpu_ns"], 0)

    def test_reuse_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"stream"
            path.write_text("".join(json.dumps(dict(scope="root_pid", pid=4, start_ticks=n, t_mono_ns=n,
                                                      read_duration_ns=0, cpu_us=0, rss_bytes=0))+"\n" for n in (1,2)))
            with self.assertRaises(ValueError):
                summarize_light(path, 0, 10, 1)

    def test_standalone(self):
        with tempfile.TemporaryDirectory() as tmp:
            for interval in (0, 20):
                path = Path(tmp)/str(interval)
                proc = subprocess.run([sys.executable, "-m", "agent_runtime_toolkits.collectors", "--output",
                                       str(path), "--interval-ms", str(interval), "--", sys.executable, "-c",
                                       "import time; time.sleep(.1); raise SystemExit(7)"])
                self.assertEqual(proc.returncode, 7)
                report = json.loads((path/"report.json").read_text())
                self.assertEqual((path/"light.jsonl").exists(), interval != 0)
                self.assertGreater(report["observer_peak_rss_bytes"], 0)
                if interval:
                    self.assertGreater(report["samples"], 0)

    def test_native_reader(self):
        import shutil
        if not shutil.which("cc") or not sys.platform.startswith("linux"):
            self.skipTest("Linux C compiler required")
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "light"
            subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror", "scripts/light_sampler.c",
                            "-o", str(binary)], check=True)
            path = Path(tmp) / "native"
            subprocess.run([binary, path, "20", "--", "sleep", ".12"], check=True)
            report = json.loads((path/"report.json").read_text())
            self.assertEqual(report["errors"], 0)
            summary = summarize_light(path/"light.jsonl", report["window_start_ns"], report["window_end_ns"], 20)
            self.assertEqual(summary["samples"], report["samples"])
            self.assertGreater(summary["samples"], 1)
            self.assertEqual(report["written_bytes"], (path/"light.jsonl").stat().st_size)
            self.assertGreater(report["sampler_cpu_ns"], 0)
            denied = subprocess.run([binary, Path(tmp)/"bad", "20", "--cgroup", "--", "touch", Path(tmp)/"wrong"],
                                    env=dict(os.environ, ART_CGROUP_PARENT=tmp), capture_output=True)
            self.assertEqual(denied.returncode, 125)
            self.assertFalse((Path(tmp)/"wrong").exists())
            if "ART_CGROUP_PARENT" in os.environ:
                for interval in (0, 20):
                    path = Path(tmp)/str(interval)
                    subprocess.run([binary, path, str(interval), "--cgroup", "--", sys.executable, "-c",
                                    'import subprocess; subprocess.run(["python3", "-c", '
                                    '"import time; data=bytearray(16777216); time.sleep(.25)"], check=True)'],
                                   check=True)
                    report = json.loads((path/"report.json").read_text())
                    self.assertEqual(report["errors"], 0)
                    self.assertFalse((Path(os.environ["ART_CGROUP_PARENT"])/report["group"]).exists())
                    self.assertGreater(report["memory_peak_bytes"], 16*1024**2)
                    self.assertEqual((path/"light.jsonl").exists(), bool(interval))
                    if interval:
                        summary = summarize_light(path/"light.jsonl", report["window_start_ns"],
                                                  report["window_end_ns"], interval)
                        self.assertGreater(summary["sampled_peak_bytes"], 16*1024**2)
                        self.assertEqual(summary["scope_identity"][0], "cgroup_v2")

    def test_cgroup_reader_rewinds_both_files(self):
        from agent_runtime_toolkits.collectors.light import sample_light
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "light.jsonl"
            (root/"cpu.stat").write_text("usage_usec 135\nuser_usec 97\n")
            (root/"memory.current").write_text("7123\n")

            class Stop:
                count = 0

                def is_set(self):
                    return self.count == 2

                def wait(self, timeout):
                    self.count += 1
                    (root/"cpu.stat").write_text("user_usec 99\nusage_usec 140\n")
                    (root/"memory.current").write_text("7456\n")

            sample_light(None, data, Stop(), 1000, root)
            self.assertEqual([(r["cpu_us"], r["memory_current_bytes"])
                              for r in map(json.loads, data.read_text().splitlines())], [(135, 7123), (140, 7456)])

    def test_gateway_recomputes_quality(self):
        from scripts.measure_gateway import analyze_run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            samples = root / "light.jsonl"
            samples.write_text("".join(json.dumps(dict(t_mono_ns=i*10**9, memory_current_bytes=500,
                               cpu_us=i*200, read_duration_ns=100, scope="cgroup_v2"))+"\n" for i in range(3)))
            (root/"spans.jsonl").write_text(json.dumps(dict(phase="idle", start_mono_ns=0, end_mono_ns=3*10**9)))
            (root/"report.json").write_text(json.dumps(dict(window_start_ns=0, window_end_ns=3*10**9,
                                             interval_ms=1000, samples=3, written_bytes=samples.stat().st_size,
                                             max_gap_ns=10**9)))
            analyze_run(root)
            report = json.loads((root/"analysis.json").read_text())
            self.assertEqual(report["lifecycle"]["phases"][0]["baseline"]["bytes"], 500)
            samples.write_text("")
            with self.assertRaises(ValueError):
                analyze_run(root)
