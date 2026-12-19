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
