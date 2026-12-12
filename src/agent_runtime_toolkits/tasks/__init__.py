"""Task inputs and independent evaluation, shared across external Harnesses."""

from dataclasses import dataclass, field
from pathlib import Path
import tomllib
from typing import Protocol

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.config import HarnessConfig


class Evaluator(Protocol):
    def evaluate(self, workspace: Path, container: str | None, archive: RunArchive, *,
                 verifier_id: str | None = None) -> str: ...


@dataclass(frozen=True)
class ExactFile:
    path: str
    content: str

    def evaluate(self, workspace: Path, container: str | None, archive: RunArchive, *,
                 verifier_id: str | None = None) -> str:
        try:
            output = (workspace / self.path).resolve(strict=True)
            if output.is_relative_to(workspace) and output.is_file() and output.read_bytes() == self.content.encode():
                return "passed"
        except (OSError, RuntimeError):
            pass
        return "failed"


@dataclass(frozen=True)
class Task:
    config: HarnessConfig
    instruction: str
    evaluator: Evaluator | None
    inputs: dict
    smoke: bool = False
    container_cwd: str | None = None
    verifier_image: str | None = None
    files: dict[str, bytes] = field(default_factory=dict)


def resolve_task(config: HarnessConfig, *, task_config: Path | None = None, task_id: str | None = None,
                 task: str | None = None,
                 workspace: Path | None = None, expected_file: str | None = None,
                 expected_content: str | None = None) -> Task:
    if task_id is not None and task_config is None:
        raise ConfigError("--task-id requires --task-config")
    if task_config is not None:
        if any(value is not None for value in (task, workspace, expected_file, expected_content)):
            raise ConfigError("--task-config cannot be combined with --task, --workspace or --expect-*")
        from .tb21 import load_log_summary
        try:
            spec = tomllib.loads(task_config.read_text(encoding="utf-8"))
            if task_id is not None:
                spec["task_id"] = task_id
            if spec.get("dataset") == "swe-bench-lite":
                from .swe_lite import load_swe_lite
                if not isinstance(spec.get("task_id"), str) or not spec["task_id"]:
                    raise ConfigError("Lite task_id must be a nonempty instance ID")
                return load_swe_lite(config, task_config.resolve().parent, spec)
            if spec.get("dataset") == "terminal-bench-2.1" and spec.get("task_id") == "log-summary-date-ranges":
                return load_log_summary(config, task_config.resolve().parent, spec)
            raise ConfigError("Only SWE-bench Lite and terminal-bench-2.1/log-summary-date-ranges are supported")
        except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
            raise ConfigError(f"Invalid task configuration or task files at {task_config}: {exc}") from exc

    smoke = task is None
    if smoke:
        task = config.smoke["task"]
        expected_file, expected_content = config.smoke["expected_file"], config.smoke["expected_content"]
    if not task:
        raise ConfigError("Task text cannot be empty")
    if (expected_file is None) != (expected_content is None):
        raise ConfigError("--expect-file and --expect-content must be supplied together")
    evaluator = None
    if expected_file is not None:
        if Path(expected_file).is_absolute() or ".." in Path(expected_file).parts:
            raise ConfigError("Expected file must stay inside the task workspace")
        evaluator = ExactFile(expected_file, expected_content)
    return Task(config, task, evaluator, {"expected_file": expected_file, "expected_content": expected_content}, smoke)
