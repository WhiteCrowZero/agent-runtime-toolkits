"""Half-duplex text. Only the agent turn is external to the native orchestrator."""

import json
import os
import time
from uuid import uuid4

from .base import Session as Base, action_json, files, outcome, read, scene

ROOT = "tau2-bench"
SETS = ("three_domain_test", "text_nontrain")
ENTRY = "tau2.evaluator.evaluator.evaluate_simulation"
AGGREGATE_ENTRY = "tau2.metrics.agent_metrics.compute_metrics"
REQUIRES = {"user_simulator"}


def needs_judge(criteria):
    basis = criteria.get("reward_basis", ["DB", "COMMUNICATE"]) or []
    return bool(
        ("NL_ASSERTION" in basis and criteria.get("nl_assertions"))
        or ("COMMUNICATE" in basis and criteria.get("communicate_info"))
    )


def catalog(root, task_set, excluded, wanted=None):
    domains = ["airline", "retail", "telecom"]
    if task_set == "text_nontrain":
        domains.extend(["banking_knowledge", "intake"])
    for domain in domains:
        selected_ids = None if wanted is None else {
            task.split("/", 1)[1] for task in wanted if task.startswith(domain + "/")
        }
        if selected_ids == set():
            continue
        folder = root / "data/tau2/domains" / domain
        path = folder / "tasks.json"
        tasks = read(path)
        if domain == "intake":
            tasks = tasks["tasks"]
        split_path = folder / "split_tasks.json"
        standard = domain in ("airline", "retail", "telecom")
        splits = read(split_path) if standard else {}
        shared = files(root, [path, split_path] if standard else [path])
        train, test = set(splits.get("train", [])), set(splits.get("test", []))
        if train & test:
            raise ValueError("Overlapping train/test IDs")
        by_id = {str(t["id"]): t for t in tasks}
        if len(by_id) != len(tasks):
            raise ValueError("Duplicate tau2 id")
        ids = by_id.keys() | test
        if selected_ids is not None:
            ids.intersection_update(selected_ids)
        for uid in sorted(ids):
            task = domain + "/" + uid
            if uid in train:
                excluded[task] = "train"
                continue
            if standard and uid not in test and not (task_set == "text_nontrain" and domain == "telecom"):
                excluded[task] = "outside test"
                continue
            split = "test" if uid in test else "extension" if standard else "base"
            extra = files(root, [folder / "tasks" / (uid + ".json")]) if domain == "banking_knowledge" else {}
            item = scene(
                task,
                split,
                shared | extra,
                domain=domain,
                native_id=uid,
                judge=needs_judge(by_id.get(uid, {}).get("evaluation_criteria") or {}),
            )
            if uid not in by_id:
                item["missing"].append("task definition")
            yield item


def requirements(root, env):
    if env.get("ART_USER_FIXTURE") == "1":
        return []
    return [] if env.get("OPENAI_API_KEY") else ["live user simulator requires ART_USER_API_KEY"]


def visible(message):
    if hasattr(message, "tool_messages"):
        return [visible(m) for m in message.tool_messages]
    return {k: getattr(message, k, None) for k in ("role", "content", "name", "error")}


class Session(Base):
    fixture = '{"name":"respond","arguments":{"text":"How can I help?"}}'

    def start(self):
        from tau2.data_model.simulation import TextRunConfig
        from tau2.multilingual.runtime import pin_language_artifacts
        from tau2.runner.build import build_text_orchestrator
        from tau2.utils.utils import get_now

        domain = self.scene["domain"]
        split = {"test": "test", "extension": "full", "base": "base"}[self.scene["split"]]
        options = {"elicitation": {"strategy": "scaffolded"}} if domain == "intake" else {}
        fixture_user = os.getenv("ART_USER_FIXTURE") == "1"
        if fixture_user:
            options["llm_user"] = "fixture"
        elif os.getenv("ART_USER_MODEL"):
            options["llm_user"] = os.environ["ART_USER_MODEL"]
        cfg = self.config = TextRunConfig(
            domain=domain,
            task_split_name=split,
            seed=self.ctx["seed"],
            llm_agent=self.ctx["model"],
            task_ids=[self.scene["native_id"]],
            **options,
        )
        loaded = pin_language_artifacts(cfg)
        task = loaded.task_index[self.scene["native_id"]]
        orch = self.orch = build_text_orchestrator(cfg, task, simulation_id=self.ctx["run_id"])
        # No local agent generation, even when the customer or a tool responds multiple times.
        orch.agent.generate_next_message = self.agent_turn
        if fixture_user:
            orch.user.generate_next_message = self.fixture_user_turn
        self.pending = None
        orch._run_start_time = get_now()
        orch._run_start_perf = time.perf_counter()
        orch.initialize()
        self.stack.callback(self.cleanup)
        self.advance()
        self.names = {t.name for t in orch.agent.tools}
        self.description += (
            ' Use "respond" with {"text":"..."} to speak to the user. '
            "Continue until done. Domain tools: " + json.dumps([t.openai_schema for t in orch.agent.tools])
        )
        self.prompt = (
            orch.agent.system_prompt
            + "\n"
            + json.dumps([visible(m) for m in orch.agent_state.messages] + [visible(orch.message)])
        )

    def cleanup(self):
        if not getattr(self, "finalized", False):
            self.orch._cleanup()

    @staticmethod
    def fixture_user_turn(message, state):
        """Exercise the native dialogue without sending a customer request."""
        from tau2.data_model.message import UserMessage

        state.messages.extend(getattr(message, "tool_messages", [message]))
        answer = UserMessage.text("Hello, I need help with my request.")
        state.messages.append(answer)
        return answer, state

    def agent_turn(self, message, state):
        if self.pending is None:
            raise RuntimeError("Missing external agent turn")
        answer, self.pending = self.pending, None
        state.messages.extend(getattr(message, "tool_messages", [message]))
        state.messages.append(answer)
        return answer, state

    def advance(self):
        orch = self.orch
        while not orch.done and orch.to_role.value != "agent":
            orch.step()
            orch._check_termination()
        self.done = orch.done
        return visible(orch.message)

    def step(self, action):
        from tau2.data_model.message import AssistantMessage, ToolCall

        name, args = action_json(action)
        if name == "respond":
            self.pending = AssistantMessage.text(args["text"])
        elif name in self.names:
            call = ToolCall(id=uuid4().hex, name=name, arguments=args)
            self.pending = AssistantMessage(role="assistant", tool_calls=[call])
        else:
            raise ValueError("Unknown domain tool")
        self.orch.step()
        self.orch._check_termination()
        return self.advance()

    def finalize(self, trace):
        from tau2.config import DEFAULT_LLM_NL_ASSERTIONS
        from tau2.data_model.simulation import TerminationReason
        from tau2.runner.elicitation import sample_run_complication

        orch, cfg = self.orch, self.config
        if not orch.done and trace["answer"]:
            self.step(json.dumps({"name": "respond", "arguments": {"text": trace["answer"]}}))
        if not orch.done:
            orch.done = True
            orch.termination_reason = TerminationReason.AGENT_STOP
        result = orch._finalize()
        self.finalized = True
        result.trial = self.ctx["trial"]
        result.language_context = orch.call_context.language
        result.complication = sample_run_complication(cfg, orch.task)
        result.policy = orch.environment.get_policy()
        task = orch.task.model_dump(mode="json")
        criteria = task.get("evaluation_criteria") or {}
        return dict(
            task=task,
            simulation=result.model_dump(mode="json"),
            config=cfg.model_dump(mode="json"),
            evaluation_type="all",
            solo_mode=False,
            strict_replay=True,
            domain=cfg.domain,
            mode=result.mode,
            reward_basis=criteria.get("reward_basis"),
            judge=(
                result.termination_reason in (TerminationReason.USER_STOP, TerminationReason.AGENT_STOP)
                and needs_judge(criteria)
            ),
            communicate_scoring=cfg.communicate_scoring.model_dump(mode="json"),
            nl_model=DEFAULT_LLM_NL_ASSERTIONS,
        )


def evaluate(data, options):
    from tau2.data_model.tasks import Task
    from tau2.data_model.simulation import SimulationRun, TextRunConfig
    from tau2.evaluator.evaluator import EvaluationType, evaluate_simulation
    from tau2.multilingual.runtime import task_context
    from tau2.orchestrator.modes import CommunicationMode
    from tau2.runner.build import _build_env_kwargs

    cfg = TextRunConfig.model_validate(data["config"])
    task = Task.model_validate(data["task"])
    simulation = SimulationRun.model_validate(data["simulation"])
    if simulation.task_id != task.id or data["domain"] != cfg.domain:
        raise ValueError("Simulation identity mismatch")
    context = task_context(cfg, task, context=simulation.language_context)
    reward = evaluate_simulation(
        simulation,
        task,
        EvaluationType.ALL,
        False,
        cfg.domain,
        mode=CommunicationMode.HALF_DUPLEX,
        strict_replay=True,
        communicate_scoring=cfg.communicate_scoring,
        customer_language=context.provider_language,
        env_kwargs=_build_env_kwargs(cfg, task, language_context=context),
    )
    return outcome(reward.model_dump(mode="json"))


def judge_config(data, models):
    return dict(
        ready=True,
        models=[],
        communicate_scoring=data.get("communicate_scoring"),
        nl_model=data.get("nl_model"),
    )


def aggregate(members):
    """Native per-domain agent metrics, never a benchmark-frame submission."""
    from tau2.data_model.simulation import Results, RewardInfo, SimulationRun, TextRunConfig
    from tau2.data_model.tasks import Task
    from tau2.metrics.agent_metrics import compute_metrics
    from tau2.runner.helpers import get_info

    tasks, simulations = {}, []
    for member in members:
        data = member["input"]
        task = Task.model_validate(data["task"])
        tasks[task.id] = task
        simulation = SimulationRun.model_validate(data["simulation"])
        simulation.reward_info = RewardInfo.model_validate(member["metrics"])
        simulations.append(simulation)
    config = TextRunConfig.model_validate(members[0]["input"]["config"])
    config.task_ids = list(tasks)
    config.num_trials = len(simulations) // len(tasks)
    info = get_info(config, tasks=list(tasks.values()))
    result = Results(info=info, tasks=list(tasks.values()), simulations=simulations)
    return outcome(compute_metrics(result).model_dump(mode="json"))
