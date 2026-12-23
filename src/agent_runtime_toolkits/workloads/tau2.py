"""Telecom Base tickets, with the external Harness driving the native Solo agent."""

import json
from pathlib import Path
import re
import time
from uuid import uuid4

from .base import Session as Base, action_json, files, outcome, read, scene

ROOT = "tau2-bench"
SETS = ("telecom_solo_base",)
ENTRY = "tau2.evaluator.evaluator.evaluate_simulation"
AGGREGATE_ENTRY = "tau2.metrics.agent_metrics.compute_metrics"
REQUIRES = set()
DATA = Path("data/tau2/domains/telecom")
DOMAIN = "telecom"


def supported(criteria):
    return (set(criteria.get("reward_basis") or []) in ({"ENV_ASSERTION"}, {"ENV_ASSERTION", "ACTION"})
            and bool(criteria.get("env_assertions")))


def ticket_warnings(raw):
    # Audit the English Solo ticket without adding private user instructions or a reference action.
    checks = (raw.get("evaluation_criteria") or {}).get("env_assertions") or []
    if any(c.get("func_name") == "assert_data_refueling_amount" for c in checks):
        if not re.search(r"\b\d+(?:\.\d+)?\s*(?:GB|gigabytes?)\b", raw.get("ticket") or "", re.I):
            return ["Refuel amount checked but no GB quantity in the Solo ticket"]
    return []


def catalog(root, task_set, excluded, wanted=None, *, preview=False):
    if task_set not in SETS:
        raise ValueError("Expected telecom_solo_base")
    folder = root / DATA
    tasks = read(folder / "tasks.json")
    splits = read(folder / "split_tasks.json")
    base = splits["base"]
    by_id = {item["id"]: item for item in tasks}
    if len(tasks) != len(by_id) or len(base) != 114 or len(set(base)) != len(base):
        raise ValueError("Expected unique Telecom IDs and 114 Base tickets")
    train, test = set(splits["train"]), set(splits["test"])
    if train & test or train | test != set(base):
        raise ValueError("Invalid Telecom Base partition")
    shared = files(root, [folder / name for name in (
        "tasks.json", "split_tasks.json", "db.toml", "user_db.toml", "main_policy_solo.md", "tech_support_manual.md"
    )])
    for uid in sorted(by_id.keys() - set(base)):
        if wanted is None or "telecom/" + uid in wanted:
            excluded["telecom/" + uid] = "outside Telecom Base"
    for uid in base:
        task = "telecom/" + uid
        if wanted is not None and task not in wanted:
            continue
        raw = by_id.get(uid, {})
        criteria = raw.get("evaluation_criteria") or {}
        item = scene(task, "base", shared, domain=DOMAIN, native_id=uid, solo_mode=True,
                     partition="train" if uid in train else "test", reward_basis=criteria.get("reward_basis"))
        if preview and (warnings := ticket_warnings(raw)):
            item["warnings"] = warnings
        if not raw.get("ticket"):
            item["missing"].append("Telecom ticket")
        if not supported(criteria) or (raw.get("initial_state") or {}).get("message_history"):
            item["unsupported"] = ["Expected assertion-based Solo ticket with no initial dialogue"]
        yield item


class Session(Base):
    fixture = '{"name":"check_network_status"}'

    def start(self):
        from tau2.data_model.simulation import TextRunConfig
        from tau2.data_model.tasks import Task
        from tau2.domains.telecom.environment import get_environment
        from tau2.orchestrator.orchestrator import Orchestrator
        from tau2.runner.build import build_agent
        from tau2.user.user_simulator import DummyUser

        # Read the English source directly. The multilingual runner pins artifacts
        # even for English and its user persona assignment is irrelevant to Solo.
        uid = self.scene["native_id"]
        raw = next(t for t in read(DATA / "tasks.json") if t["id"] == uid)
        if (not self.scene.get("solo_mode") or self.task != "telecom/" + uid or not raw.get("ticket")
                or (raw.get("initial_state") or {}).get("message_history")
                or not supported(raw["evaluation_criteria"])
                or raw["evaluation_criteria"]["reward_basis"] != self.scene["reward_basis"]):
            raise ValueError("Telecom Solo task changed")
        task = Task.model_validate(raw)
        cfg = self.config = TextRunConfig(
            domain=DOMAIN, task_split_name="base", task_ids=[uid], seed=self.ctx["seed"],
            agent="llm_agent_solo", user="dummy_user", llm_agent=self.ctx["model"], llm_user="dummy",
            communicate_scoring={"scorer": "substring"},
        )
        env = get_environment(solo_mode=True)
        agent = build_agent(cfg.agent, env, task=task, llm=cfg.llm_agent, solo_mode=True)
        self.orch = Orchestrator(
            domain=DOMAIN, agent=agent, user=DummyUser(), environment=env, task=task,
            max_steps=cfg.effective_max_steps, max_errors=cfg.max_errors, seed=cfg.seed, solo_mode=True,
            simulation_id=self.ctx["run_id"], validate_communication=cfg.enforce_communication_protocol,
            timeout=cfg.timeout,
        )
        self.stack.callback(self.cleanup)
        agent.generate_next_message = self.agent_turn
        self.started = False
        self.names = {t.name for t in agent.tools}
        self.description += ' Call {"name":"done"} to end the ticket. Available actions: ' + json.dumps(
            [t.openai_schema for t in agent.tools]
        )
        self.prompt = agent.system_prompt + (
            '\nUse the workload tool for each action. Pass a JSON string in action, e.g. '
            '{"name":"check_network_status"}. End with {"name":"done"}. There is no user to ask.'
        )

    def cleanup(self):
        if not getattr(self, "finalized", False):
            self.orch._cleanup()

    def agent_turn(self, message, state):
        if message is not None:
            state.messages.extend(getattr(message, "tool_messages", [message]))
        answer = self.orch.agent._check_if_stop_toolcall(self.pending)
        state.messages.append(answer)
        return answer, state

    def step(self, action):
        from tau2.data_model.message import AssistantMessage, ToolCall
        from tau2.utils.utils import get_now

        name, args = action_json(action)
        if name not in self.names:
            raise ValueError("Unknown Solo tool")
        orch = self.orch
        self.pending = AssistantMessage(role="assistant", tool_calls=[
            ToolCall(id=uuid4().hex, name=name, arguments=args)
        ])
        # Solo initialize() synchronously requests the very first agent turn.
        if not self.started:
            orch._run_start_time = get_now()
            orch._run_start_perf = time.perf_counter()
            orch.initialize()
            self.started = True
        else:
            orch.step()
        orch._check_termination()
        if not orch.done and orch.to_role.value == "env":
            orch.step()
            orch._check_termination()
        self.done = orch.done
        if self.done:
            self.termination_reason = orch.termination_reason.value
        messages = getattr(orch.message, "tool_messages", [orch.message])
        visible = [{k: getattr(m, k, None) for k in ("role", "content", "name", "error")} for m in messages]
        return visible[0] if len(visible) == 1 else visible

    def finalize(self, trace):
        from tau2.data_model.simulation import TerminationReason

        orch = self.orch
        if not self.started:
            raise ValueError("No Telecom action")
        if not orch.done:
            orch.done = True
            orch.termination_reason = TerminationReason.AGENT_ERROR
        result = orch._finalize()
        self.finalized = True
        result.trial = self.ctx["trial"]
        result.policy = orch.environment.get_policy()
        return dict(
            task=orch.task.model_dump(mode="json"), simulation=result.model_dump(mode="json", exclude_none=True),
            config=self.config.model_dump(mode="json", include={
                "domain", "task_split_name", "task_ids", "seed", "agent", "user", "llm_agent", "llm_user",
                "max_steps", "max_errors", "timeout", "enforce_communication_protocol", "communicate_scoring",
            }),
            evaluation_type="all",
            solo_mode=True, strict_replay=True, domain=DOMAIN, mode=result.mode,
            reward_basis=self.scene["reward_basis"], judge=False,
        )


class AssertionEvaluator:
    """Telecom subset of EnvironmentEvaluator: strict replay and native assertions only."""

    @staticmethod
    def calculate_reward(*, environment_constructor, task, full_trajectory, solo_mode, env_kwargs, strict_replay):
        from tau2.data_model.simulation import EnvAssertionCheck, RewardInfo
        from tau2.data_model.tasks import RewardType

        env = environment_constructor(solo_mode=solo_mode, **env_kwargs)
        state = task.initial_state
        env.set_state(
            initialization_data=state.initialization_data if state else None,
            initialization_actions=state.initialization_actions if state else None,
            message_history=list(full_trajectory), strict=strict_replay,
        )
        checks = []
        for assertion in task.evaluation_criteria.env_assertions:
            met = env.run_env_assertion(assertion, raise_assertion_error=False)
            checks.append(EnvAssertionCheck(env_assertion=assertion, met=met, reward=float(met)))
        reward = float(all(c.met for c in checks))
        return RewardInfo(reward=reward, env_assertions=checks, reward_basis=task.evaluation_criteria.reward_basis,
                          reward_breakdown={RewardType.ENV_ASSERTION: reward})


def evaluate(data, options):
    from tau2.data_model.tasks import Task
    from tau2.data_model.simulation import SimulationRun, TextRunConfig
    from tau2.evaluator import evaluator

    if (not data.get("solo_mode") or data["domain"] != DOMAIN or not data["strict_replay"]
            or not supported(data["task"]["evaluation_criteria"])):
        raise ValueError("Expected Telecom Solo assertion-based evaluation")
    cfg = TextRunConfig.model_validate(data["config"])
    task = Task.model_validate(data["task"])
    simulation = SimulationRun.model_validate(data["simulation"])
    if (simulation.task_id != task.id or cfg.task_ids != [task.id] or cfg.domain != DOMAIN
            or cfg.task_split_name != "base" or data["reward_basis"] != data["task"]["evaluation_criteria"]["reward_basis"]
            or cfg.agent != "llm_agent_solo" or cfg.user != "dummy_user"):
        raise ValueError("Simulation identity mismatch")
    # One isolated process per evaluation. Keep the native ALL dispatcher,
    # termination rules, action checks and combination of reward components.
    original = evaluator.EnvironmentEvaluator
    try:
        evaluator.EnvironmentEvaluator = AssertionEvaluator
        reward = evaluator.evaluate_simulation(
            simulation, task, evaluator.EvaluationType.ALL, solo_mode=True, domain=DOMAIN,
            strict_replay=True, communicate_scoring=cfg.communicate_scoring,
        )
    finally:
        evaluator.EnvironmentEvaluator = original
    return outcome(reward.model_dump(mode="json", exclude_none=True))


def aggregate(members):
    from tau2.data_model.simulation import AgentInfo, Info, Results, RewardInfo, SimulationRun, TextRunConfig, UserInfo
    from tau2.data_model.tasks import Task
    from tau2.environment.environment import EnvironmentInfo
    from tau2.metrics.agent_metrics import compute_metrics

    tasks, simulations = {}, []
    for member in members:
        data = member["input"]
        task = Task.model_validate(data["task"])
        tasks[task.id] = task
        simulation = SimulationRun.model_validate(data["simulation"])
        simulation.reward_info = RewardInfo.model_validate(member["metrics"])
        simulations.append(simulation)
    cfg = TextRunConfig.model_validate(members[0]["input"]["config"])
    # Native Results requires an in-memory Info. Avoid get_info's Git and pack lookup.
    info = Info(
        git_commit="", seed=cfg.seed, num_trials=len(simulations) // len(tasks),
        max_steps=cfg.effective_max_steps, max_errors=cfg.max_errors,
        user_info=UserInfo(implementation=cfg.user), agent_info=AgentInfo(implementation=cfg.agent, llm=cfg.llm_agent),
        environment_info=EnvironmentInfo(domain_name=DOMAIN, policy=simulations[0].policy),
    )
    result = Results(info=info, tasks=list(tasks.values()), simulations=simulations)
    # Without model billing data avg_agent_cost is NaN. Serialize it as JSON null.
    return outcome(json.loads(compute_metrics(result).model_dump_json()))
