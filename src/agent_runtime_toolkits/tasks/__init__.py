"""Resolve one task and save its submission before Docker cleanup."""

from collections.abc import Callable
import csv
from dataclasses import dataclass, field, replace
from pathlib import Path
import tomllib

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError, validate_id
from agent_runtime_toolkits.harnesses.config import HarnessConfig, cost_limit
from . import swe_lite, tb21
from .base import TaskSpec, WorkloadAdapter

WORKLOADS: dict[str, WorkloadAdapter] = {"terminal-bench-2.1": tb21, "swe-bench-lite": swe_lite}


@dataclass(frozen=True)
class Task:
    config: HarnessConfig
    instruction: str
    inputs: dict
    smoke: bool = False
    container_cwd: str | None = None
    files: dict[str, bytes] = field(default_factory=dict)
    save_submission: Callable[[str, RunArchive], None] | None = None

    spec: TaskSpec | None = None

    @property
    def budget_sources(self):
        overrides = self.spec.resource_overrides if self.spec else {}
        return {name: "workload" if name in overrides else "harness"
                for name in ("cpu_millis", "memory_mib", "swap_mib", "pids_max")}

    def check_file(self, workspace: Path) -> str:
        path = self.inputs.get("expected_file")
        if path is None:
            return "not_configured"
        try:
            output = (workspace / path).resolve(strict=True)
            if output.is_relative_to(workspace) and output.is_file():
                if output.read_bytes() == self.inputs["expected_content"].encode():
                    return "passed"
        except (OSError, RuntimeError):
            pass
        return "failed"


def load_spec(path: Path) -> dict:
    try:
        spec = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Cannot read task config {path}: {exc}") from exc
    fields = {"schema_version", "experiment_id", "dataset", "task_id", "task_timeout_s", "model_step_limit"}
    dataset = spec.get("dataset")
    if not isinstance(dataset, str) or dataset not in WORKLOADS:
        raise ConfigError(f"Unknown dataset in {path}")
    if dataset == "terminal-bench-2.1":
        fields -= {"task_timeout_s", "model_step_limit"}
        if "model_cost_limit" in spec:
            fields.add("model_cost_limit")
            spec["model_cost_limit"] = cost_limit(spec["model_cost_limit"])
    fields.update(WORKLOADS[dataset].fields(spec))
    if spec.keys() != fields or spec["schema_version"] != 1:
        raise ConfigError(f"Invalid task config version or fields in {path}: {sorted(fields ^ spec.keys())}")
    validate_id(spec["experiment_id"], "experiment_id")
    for key in ("task_timeout_s", "model_step_limit"):
        if key in fields and (type(spec[key]) is not int or spec[key] <= 0):
            raise ConfigError(f"{key} must be a positive integer")
    return spec


def read_task(path: Path, options: dict, task_id: str | None = None) -> TaskSpec:
    spec = dict(options)
    if task_id is not None:
        spec["task_id"] = task_id
    validate_id(spec["task_id"], "task_id")
    try:
        task = WORKLOADS[spec["dataset"]].load_task(path.resolve().parent, spec)
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        raise ConfigError(f"Cannot load {spec['task_id']} from {path}: {exc}") from exc
    if not task.instruction.strip():
        raise ConfigError("Empty benchmark instruction")
    if task.timeout_s <= 0 or any(type(n) is not int or n <= 0 for n in task.resource_overrides.values()):
        raise ConfigError("Invalid workload resource requirement or timeout")
    return task


def bind_task(config: HarnessConfig, options: dict, task: TaskSpec) -> Task:
    tb_agent = task.dataset == "terminal-bench-2.1" and config.harness_id in ("pi", "openhands")
    effective = replace(config, experiment_id=options["experiment_id"], task_timeout_s=task.timeout_s,
                        model_step_limit=None if tb_agent else options.get("model_step_limit", config.model_step_limit),
                        model_cost_limit=options.get("model_cost_limit") if tb_agent else config.model_cost_limit,
                        allow_internet=tb_agent and task.allow_internet, environment_image=task.image,
                        resources=replace(config.resources, **task.resource_overrides))
    return Task(effective, task.instruction, task.inputs, container_cwd=task.cwd, files=task.files,
                save_submission=WORKLOADS[task.dataset].save_submission, spec=task)


def resolve_task(config: HarnessConfig, *, task_config: Path | None = None, task_id: str | None = None,
                 task: str | None = None, workspace: Path | None = None, expected_file: str | None = None,
                 expected_content: str | None = None) -> Task:
    if task_id is not None and task_config is None:
        raise ConfigError("--task-id requires --task-config")
    if task_config is not None:
        if any(value is not None for value in (task, workspace, expected_file, expected_content)):
            raise ConfigError("--task-config cannot be combined with --task, --workspace or --expect-*")
        options = load_spec(task_config)
        return bind_task(config, options, read_task(task_config, options, task_id))
    smoke = task is None
    if smoke:
        task = config.smoke["task"]
        expected_file, expected_content = config.smoke["expected_file"], config.smoke["expected_content"]
    if not task:
        raise ConfigError("Task text cannot be empty")
    if (expected_file is None) != (expected_content is None):
        raise ConfigError("--expect-file and --expect-content must be supplied together")
    if expected_file is not None and (Path(expected_file).is_absolute() or ".." in Path(expected_file).parts):
        raise ConfigError("Expected file must stay inside the task workspace")
    return Task(config, task, {"expected_file": expected_file, "expected_content": expected_content}, smoke)
