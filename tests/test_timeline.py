import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.normalize import normalize_samples
from agent_runtime_toolkits.collectors.timeline import union_duration
from agent_runtime_toolkits.runner import run_smoke


class TimelineTests(unittest.TestCase):
    def test_overlap_and_intervals_outside_window(self) -> None:
        durations = [(95, 111), (108, 115), (118, 230), (250, 270)]
        self.assertEqual(union_duration(durations, (100, 120)), 17)
        self.assertEqual(union_duration(durations, (90, 90)), 0)

    def test_cpu_counters_are_retained_when_network_counters_are_sampled(self) -> None:
        with TemporaryDirectory() as root:
            archive = RunArchive.create(Path(root), "resource-timeline", [{"instance_id": "test"}])
            raw = "samples.raw.jsonl"
            snapshots = [
                {"pid": 1, "t_mono_ns": index * 100_000_000, "files": {
                    "cpu.stat": {"text": f"usage_usec {200 + index * 22}\nthrottled_usec {index * 9}\nnr_throttled {index}"},
                    "cpu.pressure": {"text": f"some avg10=0.0 total={index * 4}"},
                    "proc_net_dev": {"text": f"eth0: {100+index} 0 0 0 0 0 0 0 {60+index} 0 0 0 0 0 0 0"},
                }}
                for index in range(3)
            ]
            archive.write_bytes(raw, ("\n".join(json.dumps(row) for row in snapshots) + "\n").encode("utf-8"))
            coverage, summary = normalize_samples(archive, raw, "test", 0, 200_000_000, 100)
            self.assertEqual(coverage["sample_count"], 3)
            self.assertEqual(summary["instance_cpu_sample_delta_usec"], 44)
            self.assertEqual(summary["instance_cpu_throttled_delta_usec"], 18)
            self.assertEqual(summary["instance_cpu_pressure_some_delta_usec"], 8)


class PortableArchiveTests(unittest.TestCase):
    def test_moved_archive_reads_with_the_same_reference_and_hashes(self) -> None:
        with TemporaryDirectory() as source, TemporaryDirectory() as destination:
            run = run_smoke(Path(source))
            original = RunArchive.open(Path(source), run["reference"])
            moved = RunArchive.open(Path(destination), run["reference"])
            shutil.copytree(original.path, moved.path)
            self.assertEqual(moved.verify(), original.verify())
            self.assertEqual(moved.inspect()["result"], original.inspect()["result"])
