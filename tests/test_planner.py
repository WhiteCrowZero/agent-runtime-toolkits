from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.batch import load_batch, run_batch
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.tasks.base import TaskSpec
from test_three_by_two import local_matrix, DUMMY


class PlannerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = local_matrix(self.root, 1111)
        self.path.write_text(self.path.read_text().replace("warmups = 0", "warmups = 1")
                             .replace("repetitions = 1", "repetitions = 2"))
        source = HarnessSource(self.root, "fixture-v1", self.root / "configs/tasks/tb21.toml")
        for name in ("mini_swe_agent.MiniSweAgentAdapter", "pi.PiAdapter", "openhands_adapter.OpenHandsAdapter"):
            mock = patch("agent_runtime_toolkits.harnesses." + name + ".inspect_source", return_value=source)
            mock.start()
            self.addCleanup(mock.stop)
        def fake(path, spec, task_id):
            return TaskSpec(spec["dataset"], task_id, "public", "image@sha256:" + "a"*64, "/app",
                            {"prompt": b"public"}, 30, "fixture", None)
        mock = patch("agent_runtime_toolkits.planner.read_task", side_effect=fake)
        self.read = mock.start()
        self.addCleanup(mock.stop)

    def test_stable_plan_and_journal(self):
        batch = load_batch(self.path)
        plan = batch.plan
        self.assertEqual(plan, load_batch(self.path).plan)
        self.assertNotIn(DUMMY, json.dumps(plan))
        self.assertFalse((self.root / "runs").exists())
        self.assertEqual([a["cell"] for a in plan["attempts"]], list(range(1, 7)) * 3)
        self.assertEqual(sum(a["warmup"] for a in plan["attempts"]), 6)
        self.assertEqual([c["harness"] for c in plan["cells"]], ["mini-swe-agent"]*2 + ["pi"]*2 + ["openhands"]*2)
        self.assertEqual([c["input_sha256"] for c in plan["cells"]], [c["input_sha256"] for c in plan["cells"][:2]] * 3)
        with patch("agent_runtime_toolkits.batch.run_task") as stub:
            stub.return_value = {"reference": "test/id", "result": {
                "launched": True, "released": True, "execution_status": "completed", "validation_status": "not_run",
                "collection_status": "complete", "submission_status": "saved", "harness_exit_status": "Completed",
                "flags": {}}}
            report, code = run_batch(batch, self.root / "runs", self.root, "")
        self.assertEqual(code, 0)
        self.assertEqual(stub.call_count, 18)
        rows = [json.loads(s) for s in (Path(report["path"]) / "attempts.jsonl").read_text().splitlines()]
        self.assertEqual([r["seq"] for r in rows], list(range(1, 19)))
        self.assertTrue(all(r["released"] and r["status"] == "completed" for r in rows))

    def test_duplicate_ids_by_cell_and_drift(self):
        (self.path.parent / "ids.txt").write_text("same\n# skip\nsame\n")
        self.path.write_text(self.path.read_text().replace("round_robin", "by_cell")
                             .replace('task_id = "log-summary-date-ranges"', 'task_list = "ids.txt"'))
        batch = load_batch(self.path)
        self.assertEqual(len(batch.tasks), 9)
        self.assertEqual([r["cell"] for r in batch.plan["attempts"][:6]], [1, 1, 1, 2, 2, 2])
        (self.path.parent / "ids.txt").write_text("changed\n")
        with self.assertRaisesRegex(ConfigError, "changed since planning"):
            run_batch(batch, self.root / "runs", self.root, "")
        self.assertFalse((self.root / "runs").exists())

    def test_incompatible_cells_and_concurrency(self):
        original = self.read.side_effect
        self.read.side_effect = lambda *args: replace(original(*args), requires=("file",))
        batch = load_batch(self.path)
        self.assertEqual(len(batch.plan["skipped"]), 4)
        self.assertEqual({t.config.harness_id for t in batch.tasks}, {"pi"})
        self.path.write_text(self.path.read_text().replace("concurrency = 1", "concurrency = 2"))
        with self.assertRaisesRegex(ConfigError, "serial"):
            load_batch(self.path)
