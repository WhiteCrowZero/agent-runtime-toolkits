"""AssetOpsBench scenario loader, ephemeral database, native MCP tools and scorers."""

import asyncio
import csv
import importlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time
from urllib.request import urlopen

from ..edge.model import MAX_RETRIES
from .base import Session as Base, action_json, files, outcome, read, scene

ROOT = "assetopsbench"
SETS = ("suite_open", "suite_all")
ENTRY = "evaluation.evaluator.Evaluator.evaluate"
AGGREGATE_ENTRY = "evaluation.report.build_report"
REQUIRES = set()
DATA = Path("src/couchdb/scenarios_data")
IMAGE = "couchdb:3.5"


def catalog(root, task_set, excluded, wanted=None):
    profile = root / "benchmarks/scenario_suite" / (task_set.removeprefix("suite_") + ".yaml")
    code = """import json, sys
from pathlib import Path
from src.benchmark.scenario_suite_runner import load_scenario_profile
from src.evaluation.scorers import names
print(json.dumps([load_scenario_profile(Path(sys.argv[1])), names()]))"""
    groups, scorers = json.loads(
        subprocess.check_output([root / ".venv/bin/python", "-B", "-c", code, profile], cwd=root)
    )
    for group, ids in groups.items():
        for uid in ids:
            if wanted is not None and uid not in wanted:
                continue
            folder = root / DATA / ("scenario_" + uid)
            paths = [profile] + [folder / k for k in ("manifest.json", "question.txt", "groundtruth.txt")]
            paths.extend(folder.glob("*.json"))
            if paths[1].is_file():
                for spec in read(paths[1]).values():
                    for name in spec if isinstance(spec, list) else [spec]:
                        if not isinstance(name, str):
                            raise ValueError("Unsupported scenario manifest entry")
                        choices = [p / name for p in (folder, folder.parent, root / "src/couchdb")]
                        path = next((p for p in choices if p.is_file()), choices[0])
                        if not path.resolve().is_relative_to((root / "src/couchdb").resolve()):
                            raise ValueError("Invalid scenario path")
                        paths.append(path)
            meta = folder / "scenario_meta.json"
            scorer = (read(meta).get("scoring_method") if meta.is_file() else None) or "static_json"
            item = scene(uid, group, files(root, paths), judge=scorer == "llm_judge", scorer=scorer)
            if scorer != "llm_judge" and scorer not in scorers:
                item["missing"].append("native scorer " + scorer)
            if paths[1].is_file() and "workorder" not in read(paths[1]) and "iot" not in read(paths[1]):
                item["unsupported"] = ["No matching MCP service"]
            yield item


def requirements(root, env):
    if (
        not shutil.which("docker")
        or subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode
    ):
        return ["Docker with local " + IMAGE]
    return []


def provision(stack, root, home):
    """Only initialise a new, private database. Never reset a configured host database."""
    password = secrets.token_hex(24)
    ini = root / "src/couchdb/single-node.wsl.ini"
    cid = subprocess.check_output(
        [
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "-d",
            "-p",
            "127.0.0.1::5984",
            "-e",
            "COUCHDB_USER=admin",
            "-e",
            "COUCHDB_PASSWORD",
            "-v",
            f"{ini}:/tmp/single-node.ini:ro",
            IMAGE,
            "sh",
            "-ec",
            "cp /tmp/single-node.ini /opt/couchdb/etc/local.d/single-node.ini && exec /docker-entrypoint.sh couchdb",
        ],
        env=dict(os.environ, COUCHDB_PASSWORD=password),
        text=True,
    ).strip()
    stack.callback(subprocess.run, ["docker", "stop", cid], capture_output=True)
    addr = subprocess.check_output(["docker", "port", cid, "5984/tcp"], text=True).strip()
    url = "http://" + addr
    for _ in range(100):
        try:
            with urlopen(url + "/", timeout=1):
                return dict(
                    COUCHDB_URL=url,
                    COUCHDB_USERNAME="admin",
                    COUCHDB_PASSWORD=password,
                    TSFM_WORKDIR=str(home),
                    AOB_READONLY="1",
                )
        except OSError:
            time.sleep(0.2)
    raise RuntimeError("CouchDB unavailable")


class Session(Base):
    fixture = '{"name":"wo__list_workorders"}'

    def start(self):
        from couchdb.init_data import init_data
        from evaluation.loader import load_scenarios
        from evaluation import scorers

        (self.scenario,) = [s for s in load_scenarios(DATA) if s.id == self.task]
        self.prompt = self.scenario.text
        if self.scenario.scoring_method != "llm_judge":
            scorers.get(self.scenario.scoring_method)
        self.loaded = init_data(self.task, force=False)
        if not self.loaded or any(count == 0 for _, count in self.loaded.values()):
            raise RuntimeError("Incomplete scenario database")
        self.loop = self.stack.enter_context(asyncio.Runner())
        self.tools = {}
        specs = {}
        services = []
        if "workorder" in self.loaded:
            services.append("wo")
        if "iot" in self.loaded:
            services.extend(["iot", "tsfm"])
            specs["history_to_csv"] = (
                "Pass site_name, asset_id, sensor to save all matching IoT history in a CSV."
            )
        for service in services:
            server = importlib.import_module("servers." + service + ".main").mcp
            for tool in self.loop.run(server.list_tools()):
                if service == "tsfm" and tool.name not in {
                    "list_tasks",
                    "list_models",
                    "find_models",
                    "search_models",
                    "run_recipe",
                    "recipe_template",
                }:
                    continue
                key = service + "__" + tool.name
                self.tools[key] = (server, tool.name)
                specs[key] = dict(description=tool.description, parameters=tool.inputSchema)
        if not self.tools:
            raise RuntimeError("No compatible MCP tools for this scenario")
        self.description += " " + json.dumps(specs)
        self.datasets = set()

    def export_history(self, site_name, asset_id, sensor):
        from servers.iot.main import history

        path = Path(os.environ["TSFM_WORKDIR"]) / (secrets.token_hex(8) + ".csv")
        cursor = None
        with path.open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["timestamp", sensor])
            while True:
                page = history(site_name, asset_id, sensors=[sensor], cursor=cursor)
                if not hasattr(page, "observations"):
                    raise ValueError("History unavailable")
                writer.writerows(
                    [r["timestamp"], r[sensor]] for r in page.observations if r.get(sensor) is not None
                )
                cursor = page.next_cursor
                if not cursor:
                    break
        self.datasets.add(str(path))
        return {"dataset_path": str(path)}

    def step(self, action):
        name, args = action_json(action)
        if name == "history_to_csv" and "iot" in self.loaded:
            return self.export_history(**args)
        server, tool = self.tools[name]
        if tool == "run_recipe":
            recipe = args["recipe"]
            if (
                args.get("dataset_path") not in self.datasets
                or set(recipe) != {"task", "estimator"}
                or set(recipe["estimator"]) != {"model_id"}
                or not isinstance(recipe["estimator"]["model_id"], str)
            ):
                raise ValueError("Use history_to_csv and a catalog recipe with task and estimator.model_id")
            args["asset_id"] = "asset"
        result = self.loop.run(server.call_tool(tool, args))
        if isinstance(result, tuple):
            result = result[1]
        return result

    def finalize(self, trace):
        from evaluation.models import PersistedTrajectory

        if trace["answer"] is None:
            raise ValueError("Missing final answer")
        traj = PersistedTrajectory(
            run_id=self.ctx["run_id"],
            scenario_id=self.task,
            runner=self.ctx["harness"],
            model=self.ctx["model"],
            question=self.prompt,
            answer=trace["answer"],
            trajectory=dict(turns=trace["turns"], actions=self.history),
        )
        return dict(
            trajectory=traj.model_dump(mode="json"),
            scenario=self.scenario.model_dump(mode="json"),
            loaded=self.loaded,
            judge=self.scenario.scoring_method == "llm_judge",
        )


def evaluate(data, options):
    from evaluation.evaluator import Evaluator
    from evaluation.models import PersistedTrajectory, Scenario

    scenario = Scenario.model_validate(data["scenario"])
    traj = PersistedTrajectory.model_validate(data["trajectory"])
    judge = scenario.scoring_method == "llm_judge"
    if judge:
        if scenario.id != traj.scenario_id or (not options["simulated"] and traj.model != options["model"]):
            raise ValueError("Self-judging requires the original scenario and Agent model")
        report = self_judge_report(scenario, traj, options)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "scenario.jsonl"
            source.write_text(scenario.model_dump_json() + "\n", encoding="utf-8")
            target = Path(tmp) / "trajectory.json"
            target.write_text(traj.model_dump_json(), encoding="utf-8")
            report = Evaluator().evaluate(trajectories_path=target, scenarios_paths=[source])
    (row,) = report.results
    if (row.scenario_id, row.run_id) != (scenario.id, traj.run_id) or row.scenario_id != traj.scenario_id:
        raise ValueError("Scenario/trajectory mismatch")
    error = None
    if judge and row.score.rationale.startswith(("judge backend error", "judge returned unparseable")):
        error = "Judge failure"
    return outcome(
        {"score": row.score.model_dump(mode="json"), "ops": row.ops.model_dump(mode="json")},
        raw=report.model_dump(mode="json"),
        error=error,
    )


def aggregate(members):
    from evaluation.models import ScenarioResult
    from evaluation.report import build_report

    rows = [ScenarioResult.model_validate(m["native"]["results"][0]) for m in members]
    return outcome(build_report(rows).model_dump(mode="json"))


def self_judge_report(scenario, traj, options):
    """The official Evaluator requires a different judge. Label our same-model rubric separately."""
    from evaluation.evaluator import _strip_think_blocks, _trajectory_to_text
    from evaluation.metrics import metrics_from_trajectory
    from evaluation.models import ScenarioResult
    from evaluation.report import build_report
    from evaluation.scorers.llm_judge import LLMJudgeScorer

    class Backend:
        def generate(self, prompt):
            if options["simulated"]:
                return json.dumps(dict(task_completion=False, data_retrieval_accuracy=False,
                                       generalized_result_verification=False, agent_sequence_correct=False,
                                       clarity_and_justification=False, hallucinations=False, suggestions="fixture"))
            from openai import OpenAI

            with OpenAI(max_retries=MAX_RETRIES) as client:
                response = client.chat.completions.create(
                    model=options["model"], messages=[dict(role="user", content=prompt)]
                )
                return response.choices[0].message.content

    answer = _strip_think_blocks(traj.answer)
    scorer = LLMJudgeScorer(Backend(), name="fixture" if options["simulated"] else "self_judge")
    score = scorer(scenario, answer, _trajectory_to_text(traj))
    row = ScenarioResult(
        scenario_id=scenario.id, scenario_type=scenario.type, run_id=traj.run_id, runner=traj.runner,
        model=traj.model, question=traj.question, answer=answer, score=score, ops=metrics_from_trajectory(traj),
    )
    return build_report([row])
