from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.edge.gateway import encode
from agent_runtime_toolkits.remote.evaluation import history, inputs, source
from agent_runtime_toolkits.remote.evidence import check_run, lines, seal, write_lines
from agent_runtime_toolkits.remote.merge import merge
from agent_runtime_toolkits.workloads.base import read


class Merge(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.output = self.base / "merged"

    def batch(self, path, task, uid, model="demo"):
        w, case = "simuhome", "000001-pi-simuhome-1"
        scene = dict(split="test", online=False, judge=False)
        plan = dict(layout_version=7, batch_id=task * 32, cases={case: ["pi", w, task]},
                    scenes={w + "/" + task: scene}, harnesses=["pi"], task_sets={w: "snapshot"},
                    trials_by_case={case: dict(trial=1, seed=42)}, lifecycle="isolated",
                    routes={key: "http://localhost" for key in ("control", "model", w)}, mcp_clients={"pi": "adapter"},
                    max_tool_iterations={}, catalogs={w: dict(entry="native")}, calibration=False,
                    deployment="local", model=model, mode="fixed_sse", collection=dict(harness_interval_ms=200),
                    model_trace=dict(route="gateway", gateway_capture=True))
        run = SimpleNamespace(folder=path / case / uid, case=case, id=uid, w=w, h="pi", n=task, scene=scene,
                              plan=plan, prompt="test", initial_image=None, failure=None, requests=[], tools=[],
                              network=[], system=[], server_node={}, model="private-model", tool="private-tool",
                              fixture="private-fixture", host=SimpleNamespace(key="private-key", provider=(None, None)),
                              final={})
        row = seal(run, dict(meter=dict(exit_code=1)))
        (path / "plan.json").write_bytes(encode(plan))
        write_lines(path / "batch.jsonl", [row])
        return row

    def test_active_failed_runs_scores_and_backup(self):
        left, right = self.base / "left", self.output / "right"
        first = self.batch(left, "a", "1" * 32)
        second = self.batch(right, "b", "2" * 32)
        write_lines(left / "batch.jsonl", [dict(first, run_id="3" * 32), first])
        eid = "4" * 32
        folder = right.parent / "scores" / second["batch_id"] / second["run_id"] / eid
        (folder / "native").mkdir(parents=True)
        report = dict(source(second), schema_version=1, evaluation_id=eid, status="failed",
                      finished_ns=1, scope="episode", evaluation_cost={}, native_metrics={})
        files = {"source.json": source(second), "report.json": report, "native/result.json": {},
                 "metrics.schema.json": {}}
        for name, doc in files.items():
            (folder / name).write_bytes(encode(doc))
        (folder / "manifest.json").write_bytes(encode(dict(schema_version=1, files=list(files))))
        self.assertEqual(merge([left, right], self.output, True)["cases"], 2)
        self.assertTrue(right.exists())
        result = merge([left, right], self.output)
        self.assertTrue((Path(result["backup"]) / "right").exists())
        plan = read(self.output / "plan.json")
        self.assertEqual(plan["tasks"]["simuhome"], ["a", "b"])
        rows = lines(self.output / "batch.jsonl")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["case"], "000002-pi-simuhome-1")
        for row in rows:
            self.assertTrue(check_run(self.output, plan, row)["archive_ok"])
            inputs(self.output, row)
        scores = self.base / "scores" / plan["batch_id"] / second["run_id"]
        self.assertEqual(history(scores, source(rows[1])), ([dict(report, **source(rows[1]))], []))
        self.assertEqual(read(left / first["reference"] / "result.json"), first)

    def test_reject_conflicts_before_writing(self):
        left, right = self.base / "left", self.base / "right"
        self.batch(left, "a", "1" * 32)
        self.batch(right, "b", "2" * 32, "other")
        with self.assertRaisesRegex(ConfigError, "model"):
            merge([left, right], self.output)
        with self.assertRaisesRegex(ConfigError, "Duplicate"):
            merge([left, left], self.output)
        self.assertFalse(self.output.exists())
