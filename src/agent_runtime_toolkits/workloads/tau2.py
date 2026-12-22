"""Half-duplex text. Only the agent turn is external to the native orchestrator."""

from contextlib import contextmanager
import json
import time
from uuid import uuid4

from ..edge.model import MAX_RETRIES
from .base import Session as Base, action_json, files, outcome, read, scene

ROOT = "tau2-bench"
SETS = ("three_domain_test", "text_nontrain")
ENTRY = "tau2.evaluator.evaluator.evaluate_simulation"
AGGREGATE_ENTRY = "tau2.metrics.agent_metrics.compute_metrics"
REQUIRES = {"user_simulator"}


@contextmanager
def transport_retries():
    """One retry owner in this isolated worker, avoiding nested LiteLLM and SDK retries."""
    from tau2.utils import llm_utils

    original = llm_utils.completion

    def bounded(**kwargs):
        kwargs["num_retries"] = 0
        for attempt in range(MAX_RETRIES + 1):
            try:
                return original(**kwargs)
            except Exception as exc:
                code = getattr(exc, "status_code", None)
                transient = isinstance(exc, (OSError, llm_utils.litellm.APIConnectionError)) or (
                    code in (408, 409, 425, 429) or isinstance(code, int) and 500 <= code < 600
                )
                if not transient or attempt == MAX_RETRIES:
                    raise
                time.sleep(0.5 * 2 ** attempt)

    llm_utils.completion = bounded
    try:
        yield
    finally:
        llm_utils.completion = original


def needs_judge(criteria, semantic=True):
    basis = criteria.get("reward_basis", ["DB", "COMMUNICATE"]) or []
    return bool(
        ("NL_ASSERTION" in basis and criteria.get("nl_assertions"))
        or (semantic and "COMMUNICATE" in basis and criteria.get("communicate_info"))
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
        fixture_user = self.ctx["model_mode"] == "fixed_sse"
        # LiteLLM strips the provider prefix and sends the Agent's exact model ID.
        options["llm_user"] = "fixture" if fixture_user else "openai/" + self.ctx["model"]
        options["communicate_scoring"] = dict(
            scorer="semantic", judge=dict(model=options["llm_user"], model_args={})
        )
        cfg = self.config = TextRunConfig(
            domain=domain,
            task_split_name=split,
            seed=self.ctx["seed"],
            llm_agent=self.ctx["model"],
            task_ids=[self.scene["native_id"]],
            **options,
        )
        if not fixture_user:
            self.stack.enter_context(transport_retries())
            cfg.llm_args_user = dict(cfg.llm_args_user or {}, timeout=30, num_retries=0)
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

    def fixture_user_turn(self, message, state):
        """Exercise the native dialogue without sending a customer request."""
        from tau2.data_model.message import UserMessage

        state.messages.extend(getattr(message, "tool_messages", [message]))
        # The fixture includes a second customer reply before a native stop signal.
        answer = UserMessage.text("###STOP###" if self.history else "Hello, I need help with my request.")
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
        if self.done:
            self.termination_reason = orch.termination_reason.value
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
        from tau2.data_model.simulation import TerminationReason
        from tau2.runner.elicitation import sample_run_complication

        orch, cfg = self.orch, self.config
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
                and needs_judge(criteria, cfg.communicate_scoring.scorer == "semantic")
            ),
            communicate_scoring=cfg.communicate_scoring.model_dump(mode="json"),
            nl_model=cfg.llm_user,
        )


def evaluate(data, options):
    if options and not options["simulated"]:
        with transport_retries():
            return _evaluate(data, options)
    return _evaluate(data, options)


def _evaluate(data, options):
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
    if options:
        configure_judges(cfg, task, options)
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


def configure_judges(cfg, task, options):
    """Each offline evaluation runs in a fresh worker, including replays of older inputs."""
    from tau2.evaluator import evaluator_communicate as comm
    from tau2.evaluator import evaluator_nl_assertions as nl

    model = "fixture" if options["simulated"] else "openai/" + options["model"]
    if cfg.communicate_scoring.judge is not None:
        cfg.communicate_scoring.judge.model = model
        cfg.communicate_scoring.judge.model_args = {}
    # The native NL evaluator reads module constants rather than the run configuration.
    nl.DEFAULT_LLM_NL_ASSERTIONS = model
    nl.DEFAULT_LLM_NL_ASSERTIONS_ARGS = {}
    if options["simulated"]:
        from types import SimpleNamespace

        def fixture_reply(*, call_name, **kwargs):
            if call_name == "communicate_info_eval":
                reply = dict(met=False, reasoning="fixture")
            elif call_name == "nl_assertions_eval":
                reply = dict(results=[
                    dict(expectedOutcome=item, metExpectation=False, reasoning="fixture")
                    for item in task.evaluation_criteria.nl_assertions
                ])
            else:
                raise ValueError("Unexpected fixture judge call")
            return SimpleNamespace(content=json.dumps(reply))

        comm.generate = nl.generate = fixture_reply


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
