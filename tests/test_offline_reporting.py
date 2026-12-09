import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.reporting.offline import compare, export


class OfflineReportingTests(unittest.TestCase):
    def test_separates_conditions_and_counts_pass_and_completion_independently(self) -> None:
        with TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "runs"
            refs = []
            for cpu, execution, validation, launched in (
                (500, "completed", "passed", True),
                (500, "timeout", "passed", True),
                (500, "launch_error", "not_run", False),
                (1000, "completed", "passed", True),
            ):
                archive = RunArchive.create(root, "compare-tests", [{"instance_id": "one", "harness": "calibration"}])
                refs.append(archive.reference)
                archive.write_json("config.resolved.json", {"resources": {"cpu_millis": cpu}})
                archive.write_json("inputs.json", {"task_id": "fixed"})
                archive.write_json("environment.json", {"system": "Linux"})
                archive.write_json("result.json", {
                    "execution_status": execution, "validation_status": validation, "launched": launched,
                    "summary": {"instance_cpu_usage_usec": 120} if execution == "completed" else {},
                })
                archive.write_bytes("events.jsonl", b'{"kind":"finished"}\n')
                archive.seal(("config.resolved.json", "inputs.json", "environment.json", "result.json", "events.jsonl"), {})
            unsealed = RunArchive.create(root, "compare-tests", []).reference
            output = base / "report"
            report = compare(root, "compare-tests", ["cpu_millis"], output)
            self.assertEqual(report["unsealed_skipped"], [unsealed])
            group = next(row for row in report["groups"] if row["variant"]["cpu_millis"] == 500)
            self.assertEqual((group["attempts"], group["launched"], group["task_passed"], group["completed"]), (3, 2, 2, 1))
            self.assertEqual(group["metrics"]["instance_cpu_usage_usec"]["samples"], [{"run": refs[0], "value": 120}])
            self.assertIsNone(group["metrics"]["instance_cpu_usage_usec"]["p95"])
            self.assertIsNone(group["metrics"]["instance_memory_sample_max_bytes"]["median"])
            self.assertEqual(export(root, "compare-tests", output)["runs"], 4)
            with (output / "events.csv").open(encoding="utf-8", newline="") as stream:
                self.assertEqual(len(list(csv.DictReader(stream))), 4)
