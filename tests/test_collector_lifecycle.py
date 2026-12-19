import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_runtime_toolkits.collectors.lifecycle import MemorySeries, lifecycle


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"stream"
            path.write_text("".join(json.dumps(dict(t_mono_ns=100+i*10, read_duration_ns=2,
                                scope="root_pid", pid=1, start_ticks=1, rss_bytes=v))+"\n"
                                for i, v in enumerate([10,10,20,30,15,15,40,35,12,12])))
            self.series = MemorySeries.load(path, 100)
        self.events = [dict(phase=phase, session_id="s", episode_id=str(i), start_mono_ns=i*20,
                            end_mono_ns=i*20+20) for i, phase in enumerate(["idle","episode","idle","episode","idle"])]

    def test_sequential(self):
        report = lifecycle(self.events, self.series)
        self.assertEqual(report["metric"], "rss_bytes")
        first, second = report["episodes"]
        self.assertEqual(first["extra_bytes"], 20)
        self.assertEqual(first["retained_bytes"], 5)
        self.assertEqual(first["recovery"], .75)
        self.assertEqual(second["extra_bytes"], 25)
        self.assertEqual(second["retained_bytes"], -3)
        self.assertEqual(report["phases"][1]["memory"]["mean_bytes"], 25)

    def test_no_false_attribution(self):
        self.events[2]["session_id"] = "other"
        self.assertIsNone(lifecycle(self.events, self.series)["episodes"][0]["retained_bytes"])
        self.events[1]["end_mono_ns"] = 75
        for episode in lifecycle(self.events, self.series)["episodes"]:
            self.assertEqual(episode["reason"], "overlapping_runtime_activity")
        self.assertEqual(self.series.window(1,11)["points"], 0)
        self.assertIsNone(self.series.window(0,10)["byte_seconds"])
        self.assertEqual(self.series.window(0,None)["reason"], "incomplete_interval")

    def test_idle_cpu_uses_observed_span(self):
        self.series.cpu_us = [1, 2, 3, 4, 7, 6, 8, 9, 10, 11]
        self.assertEqual(self.series.window(0, 20)["cpu_delta_us"], 1)
        self.assertIsNone(self.series.window(0, 5)["cpu_mean_cores"])
        self.assertIsNone(self.series.window(40, 60)["cpu_delta_us"])

    def test_idle_settling_and_unstable_tail(self):
        events = [dict(phase=phase, start_mono_ns=start, end_mono_ns=end)
                  for phase, start, end in [("idle", 0, 60), ("episode", 60, 80), ("idle", 80, 100)]]
        self.series.values = [65, 64, 63, 41, 20, 20, 50, 40, 24, 24]
        result = lifecycle(events, self.series)
        first = result["phases"][0]
        self.assertEqual(first["memory"]["median_bytes"], 52)
        self.assertEqual(first["baseline"]["bytes"], 20)
        self.assertEqual(result["episodes"][0]["retained_bytes"], 4)
        self.series.values[5] = 30
        result = lifecycle(events, self.series)
        self.assertEqual(result["phases"][0]["baseline"]["reason"], "unstable_idle")
        self.assertIsNone(result["episodes"][0]["retained_bytes"])
