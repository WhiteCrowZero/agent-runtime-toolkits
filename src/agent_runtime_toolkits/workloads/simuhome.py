"""One private simulator per episode. Never invoke run_single_config for regrading."""

from importlib import import_module
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
from types import SimpleNamespace

from ..retry import MAX_RETRIES
from .base import Session as Base, action_json, files, outcome, read, scene

ROOT = "simuhome"
SETS = ("snapshot",)
ENTRY = "src.pipelines.episode_evaluation.runner._EVALUATOR_REGISTRY"
AGGREGATE_ENTRY = "src.pipelines.episode_evaluation.aggregate_results.aggregate_results_for_dir"
REQUIRES = set()


def catalog(root, task_set, excluded, wanted=None, *, preview=False):
    folder = root / "data/benchmark"
    if wanted is None:
        paths = sorted(folder.glob("*.json"))
    else:
        paths = [folder / (uid + ".json") for uid in wanted if Path(uid).name == uid]
    for path in paths:
        if not path.is_file():
            continue
        episode = read(path)
        meta = episode["meta"]
        qt, case = meta["query_type"], meta["case"]
        online = case == "feasible" and (qt == "qt2" or qt.startswith("qt4-"))
        judge = case == "infeasible" or qt == "qt1"
        item = scene(
            path.stem,
            qt + "/" + case,
            files(root, [path]),
            online=online,
            judge=judge,
            episode_seed=meta["seed"],
            conflict_type=meta.get("conflict_type"),
        )
        item["missing"].extend(k for k in ("query", "initial_home_config", "eval") if not episode.get(k))
        yield item


class Session(Base):
    fixture = '{"name":"get_rooms"}'

    def start(self):
        import uvicorn
        from src.agents import tools
        from src.clients.smarthome_client import SmartHomeClient
        from src.pipelines.episode_evaluation.runner import _require_ok_response
        from src.simulator.api.app import app

        self.episode = read(Path("data/benchmark") / (self.task + ".json"))
        sock = self.stack.enter_context(socket.socket())
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1]) + "/api"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        self.stack.callback(thread.join, 5)
        self.stack.callback(setattr, server, "should_exit", True)
        while thread.is_alive() and not server.started:
            time.sleep(0.02)
        self.client = SmartHomeClient(base_url=url, timeout=30)
        _require_ok_response(
            self.client.reset_simulation(self.episode["initial_home_config"]), context="reset"
        )
        tools.set_tool_config(tools.ToolConfig(base_url=url, timeout=30))
        self.available = dict(tools.TOOL_REGISTRY)
        # The optional vector lookup requires its own paid embeddings provider.
        if not self.scene.get("cluster_doc"):
            self.available.pop("get_cluster_doc", None)
        elif not os.getenv("OPENAI_API_KEY") or "get_cluster_doc" not in self.available:
            raise RuntimeError("Configured SimuHome document search unavailable")
        docs = {k: (v.__doc__ or "").strip() for k, v in self.available.items()}
        self.description += " " + json.dumps(docs, ensure_ascii=False)
        self.prompt = json.dumps(
            dict(
                query=self.episode["query"],
                user_location=self.episode.get("user_location"),
                current_time=self.episode["initial_home_config"].get("base_time"),
            )
        )
        self.calls = []
        self.started = time.perf_counter()

    def step(self, action):
        from src.agents.tools import run_tool

        name, args = action_json(action)
        if name not in self.available:
            raise ValueError("Unknown tool")
        observation = run_tool(name, args)
        self.calls.append(SimpleNamespace(tool=name, params=args, observation=observation))
        self.done = name == "finish" and "answer" in args
        return observation

    def finalize(self, trace):
        from src.pipelines.episode_evaluation import runner
        from src.pipelines.episode_evaluation.strategy_adapters import StrategyArtifacts

        duration = time.perf_counter() - self.started
        time.sleep(0.5)
        state = runner._require_ok_response(self.client.get_home_state(), context="get_home_state")
        steps = [dict(action=c.tool, action_input=c.params, observation=c.observation) for c in self.calls]
        answer = self.calls[-1].params["answer"] if self.done else trace["answer"]
        if not self.done and answer is not None:
            steps.append(dict(action="finish", action_input={"answer": answer}))
        storage = dict(
            steps=steps,
            trace_type="react",
            final_answer=answer,
            raw_responses=[r["text"] for r in trace["turns"]],
        )
        artifacts = StrategyArtifacts(
            SimpleNamespace(tool_calls=self.calls), storage, {"steps": steps, "trace_type": "react"}
        )
        payload = runner._merge_evaluation_payload(
            dict(
                episode=self.episode,
                final_home_state=state,
                tools_invoked=runner._serialize_tool_calls(self.calls),
            ),
            artifacts.evaluation_payload,
        )
        data = dict(payload=payload, duration=duration, evaluator=module_for(payload))
        if self.scene["online"]:
            data["online"] = evaluate(data, {}, self.client)
        return data


def module_for(payload):
    from src.pipelines.episode_evaluation.runner import _EVALUATOR_REGISTRY

    meta = payload["episode"]["meta"]
    return _EVALUATOR_REGISTRY[meta["query_type"], meta["case"]]


def evaluate(data, options, client=None):
    from src.pipelines.episode_evaluation.aggregate_results import _is_infra_error
    from src.agents.providers.openai_provider import OpenAIChatProvider

    payload = data["payload"]
    module = module_for(payload)
    judges = []
    if options.get("simulated"):
        judges = [SimpleNamespace(generate=lambda messages: "B") for _ in range(3)]
    elif options:
        for _ in range(3):
            judge = OpenAIChatProvider(
                model=options["model"],
                api_key=os.environ["OPENAI_API_KEY"],
                api_base=os.environ["OPENAI_BASE_URL"],
                max_retries=0,
            )
            judge._client.max_retries = MAX_RETRIES
            judges.append(judge)
    result = import_module(module).evaluate(dict(payload, client=client), judges)
    error = (result.get("error_type") or "infra") if _is_infra_error(result, result["score"]) else None
    return outcome(result, raw={"module": module, "evaluation_result": result}, error=error)


def aggregate(members):
    from src.pipelines.episode_evaluation.aggregate_results import aggregate_results_for_dir

    with tempfile.TemporaryDirectory() as tmp:
        for index, member in enumerate(members):
            data = member["input"]
            payload = data["payload"]
            row = dict(
                payload["episode"]["meta"],
                duration=data["duration"],
                steps=payload["steps"],
                tools_invoked=payload["tools_invoked"],
                evaluation_result=member["metrics"],
            )
            (Path(tmp) / f"{index}.json").write_text(json.dumps(row))
        return outcome(aggregate_results_for_dir(tmp))
