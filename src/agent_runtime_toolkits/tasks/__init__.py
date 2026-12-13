"""Resolve one task and save its submission before Docker cleanup."""

from collections.abc import Callable
import csv
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
import re
import tomllib

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError, validate_id
from agent_runtime_toolkits.harnesses.config import HarnessConfig


@dataclass(frozen=True)
class Task:
    config: HarnessConfig
    instruction: str
    inputs: dict
    smoke: bool = False
    container_cwd: str | None = None
    files: dict[str, bytes] = field(default_factory=dict)
    save_submission: Callable[[str, RunArchive], None] | None = None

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


def pinned_image(root: Path, image: str) -> str:
    path = root / "first-batch/pulled-images.tsv"
    with path.open(encoding="utf-8") as stream:
        matches = [row["repo_digests"] for row in csv.DictReader(stream, delimiter="\t") if row["image"] == image]
    name = image.rsplit(":", 1)[0]
    if len(matches) != 1 or not re.fullmatch(re.escape(name) + "@sha256:[0-9a-f]{64}", matches[0]):
        raise ConfigError(f"Expected a unique pinned Docker digest for {image} in {path}")
    return matches[0]


def load_spec(path: Path) -> dict:
    try:
        spec = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Cannot read task config {path}: {exc}") from exc
    fields = {"schema_version", "experiment_id", "dataset", "task_id", "task_timeout_s", "model_step_limit"}
    if spec.get("dataset") == "terminal-bench-2.1":
        fields.update({"task_dir", "image_digest", "sha256"} if "task_dir" in spec else {"dataset_root"})
    elif spec.get("dataset") == "swe-bench-lite":
        from .swe_lite import TEST_SHA256
        spec.setdefault("test_sha256", TEST_SHA256)
        fields.update({"dataset_root", "test_sha256"})
    else:
        raise ConfigError(f"Unknown dataset in {path}")
    if spec.keys() != fields or spec["schema_version"] != 1:
        raise ConfigError(f"Invalid task config version or fields in {path}: {sorted(fields ^ spec.keys())}")
    validate_id(spec["experiment_id"], "experiment_id")
    for key in ("task_timeout_s", "model_step_limit"):
        if type(spec[key]) is not int or spec[key] <= 0:
            raise ConfigError(f"{key} must be a positive integer")
    return spec


def resolve_task(config: HarnessConfig, *, task_config: Path | None = None, task_id: str | None = None,
                 task: str | None = None, workspace: Path | None = None, expected_file: str | None = None,
                 expected_content: str | None = None) -> Task:
    if task_id is not None and task_config is None:
        raise ConfigError("--task-id requires --task-config")
    if task_config is not None:
        if any(value is not None for value in (task, workspace, expected_file, expected_content)):
            raise ConfigError("--task-config cannot be combined with --task, --workspace or --expect-*")
        spec = load_spec(task_config)
        if task_id is not None:
            spec["task_id"] = task_id
        validate_id(spec["task_id"], "task_id")
        config = replace(config, experiment_id=spec["experiment_id"], task_timeout_s=spec["task_timeout_s"],
                         model_step_limit=spec["model_step_limit"])
        if spec["dataset"] == "swe-bench-lite":
            from .swe_lite import load_task
        else:
            from .tb21 import load_task
        try:
            resolved = load_task(config, task_config.resolve().parent, spec)
        except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
            raise ConfigError(f"Cannot load {spec['task_id']} from {task_config}: {exc}") from exc
        if not resolved.instruction.strip():
            raise ConfigError("Empty benchmark instruction")
        resolved.inputs["sha256"] = {name: sha256(data).hexdigest() for name, data in resolved.files.items()}
        return resolved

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
