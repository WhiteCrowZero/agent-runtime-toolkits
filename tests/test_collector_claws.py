import json
from pathlib import Path
import tempfile
import unittest

from scripts.claw_report import report


class GatewayReportTests(unittest.TestCase):
    def test_recompute_and_pair_within_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            for pair, baseline, change in [(0, 100, 10), (1, 200, 40)]:
                for mode in ("off", "light200"):
                    folder = root / f"zeroclaw-{pair}-{mode}"
                    folder.mkdir()
                    duration = (baseline + (change if mode == "light200" else 0)) * 1_000_000
                    (folder / "latency.json").write_text(json.dumps([duration]))
                    (folder / "spans.jsonl").write_text(json.dumps(dict(phase="episode", start_mono_ns=0,
                                                                        end_mono_ns=duration)))
                    reader = dict(scope="cgroup_v2", errors=0, oom_kill=0, exit_code=143, interval_ms=0,
                                  observer_cpu_ns=20, observer_peak_rss_bytes=100, cpu_us=50, memory_peak_bytes=80,
                                  window_start_ns=0, window_end_ns=400_000_000, sampler_cpu_ns=0, written_bytes=0)
                    if mode == "light200":
                        points = folder / "light.jsonl"
                        points.write_text("".join(json.dumps(dict(t_mono_ns=i*200_000_000, scope="cgroup_v2",
                                              read_duration_ns=5, memory_current_bytes=60, cpu_us=30*i))+"\n"
                                              for i in range(2)))
                        reader.update(interval_ms=200, samples=2, max_gap_ns=200_000_000, sampler_cpu_ns=10,
                                      written_bytes=points.stat().st_size)
                    (folder / "report.json").write_text(json.dumps(reader))
                    rows.append(dict(reader, harness="zeroclaw", pair=pair, mode=mode, median_ns=duration,
                                     p95_ns=duration, burst_ns=duration, periodic_cpu_ns=reader["sampler_cpu_ns"],
                                     sample_bytes=reader["written_bytes"], requests=1))
            journal = root / "journal.jsonl"
            journal.write_text("".join(json.dumps(row) + "\n" for row in rows))
            result = report(root)["zeroclaw"]["light200"]
            self.assertAlmostEqual(result["paired_change"]["burst_ns"], .15)
            self.assertEqual(result["bursts_with_samples"], 2)
            journal.write_text("".join(json.dumps(row) + "\n" for row in rows[:-1]))
            with self.assertRaisesRegex(ValueError, "Unmatched"):
                report(root)
            journal.write_text("".join(json.dumps(row) + "\n" for row in rows))
            points.write_text("")
            with self.assertRaisesRegex(ValueError, "evidence"):
                report(root)
