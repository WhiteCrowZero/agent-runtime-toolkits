"""Offline fixtures for native task selection and protocol boundaries."""

import json
from pathlib import Path
import tempfile
import unittest

from agent_runtime_toolkits.remote.plan import plan, verify_plan
from agent_runtime_toolkits.remote.evidence import assess
from agent_runtime_toolkits.remote.server import agent_trace
from agent_runtime_toolkits.workloads import simuhome, tau2


class Workloads(unittest.TestCase):
    def test_snapshot_discovers_non_contiguous_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data/benchmark"
            data.mkdir(parents=True)
            for seed in (2, 125):
                episode = dict(
                    meta=dict(seed=seed, query_type="qt4-2", case="feasible"),
                    initial_home_config={"base_time": "x"},
                    query="q",
                    eval={"goals": []},
                )
                (data / f"x_{seed}.json").write_text(json.dumps(episode))
            rows = list(simuhome.catalog(root, "snapshot", {}))
            self.assertEqual({r["task"] for r in rows}, {"x_125", "x_2"})
            self.assertTrue(all(r["online"] and not r["judge"] for r in rows))

    def test_telecom_base_includes_train_and_test_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / tau2.DATA
            folder.mkdir(parents=True)
            ids = [str(i) for i in range(114)]
            splits = dict(base=ids, train=ids[:74], test=ids[74:])
            tasks = [dict(id=i, ticket="fix", evaluation_criteria=dict(
                reward_basis=["ENV_ASSERTION"], env_assertions=[{}])) for i in ids + ["extra"]]
            tasks[1]["evaluation_criteria"]["reward_basis"].append("DB")
            tasks[2]["ticket"] = None
            (folder / "tasks.json").write_text(json.dumps(tasks))
            (folder / "split_tasks.json").write_text(json.dumps(splits))
            excluded = {}
            rows = list(tau2.catalog(root, "telecom_solo_base", excluded))
            self.assertEqual([r["task"] for r in rows], ["telecom/" + i for i in ids])
            self.assertEqual(sum(r["partition"] == "train" for r in rows), 74)
            self.assertEqual(list(excluded), ["telecom/extra"])
            self.assertTrue(all(r["solo_mode"] and not r["judge"] for r in rows))
            self.assertTrue(rows[1]["unsupported"])
            self.assertIn("Telecom ticket", rows[2]["missing"])
            self.assertFalse(list(tau2.catalog(root, tau2.SETS[0], {}, ["telecom/extra"])))
            with self.assertRaises(ValueError):
                list(tau2.catalog(root, "text_nontrain", {}))

    def test_new_workload_and_large_plan(self):
        ids = ["a/中文/" + str(i) for i in range(501)]
        catalog = dict(ids=ids, blocked=[], requires=["image"])
        scenes = {"new/" + uid: dict(missing=[], judge=False) for uid in ids}
        base = dict(
            workloads=["new"],
            calibration=False,
            harnesses=["pi", "dsh"],
            tasks={"new": "all"},
            vision=True,
            trials=2,
            seed=7,
            layout_version=7,
            catalogs={"new": catalog},
            scenes=scenes,
        )
        doc = plan(base, {})
        verify_plan(dict(doc, batch_id="a" * 32))
        self.assertEqual(doc["count"], 2004)
        self.assertEqual({x["seed"] for x in doc["trials_by_case"].values()}, {7})
        self.assertEqual(doc["blocked"], 0)
        self.assertEqual(plan(dict(base, vision=False), {})["blocked"], 2004)
        self.assertEqual(len(set(doc["cases"])), 2004)
        self.assertTrue(all("/" not in name for name in doc["cases"]))
        self.assertCountEqual(
            [(h, t, doc["trials_by_case"][case]["trial"]) for case, (h, _, t) in doc["cases"].items()],
            [(h, t, i) for h in base["harnesses"] for t in ids for i in (1, 2)],
        )

    def test_no_tool_and_corrected_tool_error(self):
        req = dict(request_id="r", ok=True, input={}, dropped_bytes=0, finish_reason="stop", text="0")
        self.assertEqual(agent_trace([req])["answer"], "0")
        for tools in ([], [dict(ok=False), dict(ok=True)]):
            result = assess(
                dict(model_trace={"route": "gateway"}), dict(meter={"exit_code": 0}), [req], tools, [], []
            )
            self.assertEqual(result["execution_status"], "completed")
            self.assertFalse(result["collection_complete"])
