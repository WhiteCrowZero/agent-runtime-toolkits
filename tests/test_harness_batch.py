"""Exercise the batch loop with a stub runner and tiny local input files."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.batch import load_batch, run_batch
from agent_runtime_toolkits.harnesses.config import load_harness_config
from agent_runtime_toolkits.tasks import load_spec
from agent_runtime_toolkits.tasks.swe_lite import TEST_SHA256

ROOT = Path(__file__).resolve().parents[1]


class HarnessBatchTests(unittest.TestCase):
    def test_lite_keeps_default_or_explicit_dataset_pin(self):
        config = ROOT / "configs/tasks/swe-lite.toml"
        self.assertEqual(load_spec(config)["test_sha256"], TEST_SHA256)
        with TemporaryDirectory() as tmp:
            custom = Path(tmp) / "custom.toml"
            custom.write_text(config.read_text() + f'\ntest_sha256 = "{"a" * 64}"\n')
            self.assertEqual(load_spec(custom)["test_sha256"], "a" * 64)

    def test_list_continues_after_missing_task_and_timeout_without_grading(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tasks.txt").write_text("a\n# skip\nmissing\n\nb\n")
            (root / "first-batch").mkdir()
            image = "example/test:1"
            (root / "first-batch/pulled-images.tsv").write_text(
                f"image\trepo_digests\n{image}\texample/test@sha256:{'1' * 64}\n")
            for name in ("a", "b"):
                directory = root / "terminal-bench-2-1" / name
                directory.mkdir(parents=True)
                (directory / "instruction.md").write_text(name)
                (directory / "task.toml").write_text(
                    f'[task]\nname = "terminal-bench/{name}"\n[agent]\ntimeout_sec = 600\n'
                    f'[environment]\ndocker_image = "{image}"\ncpus = 1\nmemory_mb = 2048\n')
            (root / "tb.toml").write_text((ROOT / "configs/tasks/tb21.toml").read_text().replace(
                "../../../workloads/terminal-bench-2.1", "."))
            matrix = root / "batch.toml"
            matrix.write_text('schema_version = 1\nexperiment_id = "demo"\nharness_config = "mini.toml"\n'
                              'warmups = 0\nrepetitions = 1\norder = "round_robin"\n'
                              'tasks = [{config = "tb.toml", task_list = "tasks.txt"}]\n')
            config = load_harness_config(ROOT / "configs/harnesses/mini-swe-agent.toml")
            with patch("agent_runtime_toolkits.planner.load_harness_config", return_value=config):
                batch = load_batch(matrix)

            def stub(task, root, *, batch_context):
                self.assertEqual(task.instruction, batch_context["task_id"])
                return {"reference": "demo/" + task.instruction, "result": {
                    "launched": True, "execution_status": "timeout" if task.instruction == "a" else "completed",
                    "validation_status": "not_run", "submission_status": "saved", "collection_status": "complete",
                    "harness_exit_status": "LimitsExceeded", "flags": {}, "errors": []}}

            with patch("agent_runtime_toolkits.batch.run_task", side_effect=stub):
                result, code = run_batch(batch, root, root, "")
            rows = [json.loads(line) for line in (Path(result["path"]) / "attempts.jsonl").read_text().splitlines()]
            self.assertEqual(code, 3)
            self.assertEqual([row["status"] for row in rows], ["failed", "environment_error", "completed"])
            self.assertEqual(rows[-1]["harness_exit_status"], "LimitsExceeded")
            self.assertNotIn("reward", rows[-1])
            self.assertEqual(result["completed"], 1)

    def test_cancel_and_archive_error_stop_repeated_attempts(self):
        from agent_runtime_toolkits.archive.store import ArchiveError
        from agent_runtime_toolkits.batch import Batch
        for failure in ("cancelled", "archive_error"):
            with self.subTest(failure=failure), TemporaryDirectory() as tmp:
                plan = {"experiment_id": "test", "attempts": [
                    {"cell": 1, "seq": n, "round": n, "warmup": n == 1} for n in range(1, 4)]}
                batch = Batch(plan, (), (object(),))
                with patch("agent_runtime_toolkits.batch.run_task") as stub:
                    if failure == "archive_error":
                        stub.side_effect = ArchiveError("cannot seal")
                    else:
                        stub.return_value = {"reference": "test/ref", "result": {
                            "launched": True, "execution_status": "cancelled", "validation_status": "not_run",
                            "collection_status": "partial", "submission_status": "not_saved",
                            "harness_exit_status": None, "flags": {}}}
                    report, code = run_batch(batch, Path(tmp), ROOT, "")
                stub.assert_called_once()
                self.assertEqual(code, 4 if failure == "archive_error" else 1)
                self.assertEqual(report["not_launched"], 2)
                rows = [json.loads(line) for line in (Path(report["path"]) / "attempts.jsonl").read_text().splitlines()]
                self.assertEqual([row["reason"] for row in rows[1:]], [failure, failure])
