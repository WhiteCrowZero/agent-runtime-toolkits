"""Exercise the actual embedded reader with private proc/cgroup fixtures."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from agent_runtime_toolkits.archive.harness_layout import _verify_fields
from agent_runtime_toolkits.collectors.harness_trace import _link_samples
from agent_runtime_toolkits.collectors.session import summarize
from agent_runtime_toolkits.runtimes.docker import CGROUP_READER


@unittest.skipUnless(sys.platform == "linux", "Linux counter reader")
class ContainerSamplerTests(unittest.TestCase):
    def test_standard_core_rewinds_and_boundaries_stay_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = root / "control"
            pending = control / "tool-snapshots/pending"
            pending.mkdir(parents=True)
            group = root / "sys/fs/cgroup/task"
            group.mkdir(parents=True)
            for pid, scope in (("10", "task"), ("self", "observer")):
                folder = root / "proc" / pid
                folder.mkdir(parents=True)
                (folder / "cgroup").write_text("0::/" + scope)
            for key, value in {"cpu.stat": "usage_usec 100", "memory.current": "400", "memory.events": "oom 0",
                               "pids.current": "2", "memory.peak": "500", "memory.stat": "anon 100",
                               "cgroup.procs": "10\n11", "cgroup.threads": "10\n11"}.items():
                (group / key).write_text(value)
            script = CGROUP_READER.replace("Path(os.sep)", f"Path({tmp!r})")
            cmd = [sys.executable, "-c", script, "task", "10", "", "30", "4", "standard", "fixed"]
            with subprocess.Popen(cmd) as reader:
                try:
                    until = time.monotonic() + 3
                    while not (control / "sampler-ready").exists() and time.monotonic() < until:
                        time.sleep(.01)
                    samples = control / "samples.raw.jsonl"
                    first = json.loads(samples.read_bytes().splitlines()[0])
                    self.assertEqual(first["sample_kind"], "full")
                    time.sleep(.1)
                    (group / "cpu.stat").write_text("usage_usec 200")
                    token = "a" * 32
                    (pending / (token + ".request")).touch()
                    response = pending.parent / (token + ".json")
                    while not response.exists() and time.monotonic() < until:
                        time.sleep(.01)
                    self.assertEqual(json.loads(response.read_bytes())["sample_kind"], "full")
                    time.sleep(.1)
                finally:
                    (control / "stop-sampling").touch()
                self.assertEqual(reader.wait(timeout=4), 0)
            self.assertEqual(json.loads((control / "terminal.json").read_bytes())["sample_kind"], "full")
            points = [json.loads(line) for line in samples.read_bytes().splitlines()]
            core = [point for point in points if point["sample_kind"] == "core"]
            self.assertEqual(core[-1]["files"]["cpu.stat"]["text"], "usage_usec 200")
            self.assertFalse(core[-1]["process_detail"])
            self.assertNotIn("memory.stat", core[-1]["files"])
            self.assertEqual(core[-1]["process_count"], 2)
            start, end = first["t_utc_ns"], points[-1]["t_utc_ns"]
            quality = summarize(samples, [], "container", 30, start, end, utc=True)
            self.assertEqual(quality["sample_kinds"]["core"], len(core))
            _verify_fields(quality["sample_fields"], len(points))
            self.assertEqual(quality["sample_fields"]["fields"]["memory.stat"]["missing"],
                             {"not_scheduled": len(core)})
            calls = [{}]
            _link_samples(calls, [dict(start_mono_ns=0, end_mono_ns=end-start, duration_ns=end-start)],
                          samples, start, [], 10)
            self.assertEqual(calls[0]["samples_with_extra_process"], len(core))
