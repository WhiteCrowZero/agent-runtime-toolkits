"""Public, Harness-independent workload contract. Implemented by dataset modules."""

import csv
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
import re
from typing import Protocol

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError, validate_id


@dataclass(frozen=True, slots=True)
class TaskSpec:
    dataset: str
    task_id: str
    instruction: str
    image: str
    cwd: str
    files: dict[str, bytes]
    timeout_s: int
    submission_type: str
    scorer: str | None
    metadata: dict = field(default_factory=dict)
    resource_overrides: dict[str, int] = field(default_factory=dict)
    requires: tuple[str, ...] = ("docker", "shell")

    @property
    def inputs(self):
        return {**self.metadata, "dataset": self.dataset, "task_id": self.task_id,
                "submission_type": self.submission_type, "scorer": self.scorer,
                "sha256": {name: sha256(data).hexdigest() for name, data in self.files.items()}}


class WorkloadAdapter(Protocol):
    def fields(self, spec: dict) -> set[str]: ...
    def list_tasks(self, base: Path, spec: dict) -> list[str]: ...
    def load_task(self, base: Path, spec: dict) -> TaskSpec: ...
    def save_submission(self, container: str, archive: RunArchive) -> None: ...


def read_ids(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ConfigError(f"Cannot read task list {path}: {exc}") from exc
    ids = [validate_id(line.strip(), "task_id") for line in lines if line.strip() and not line.lstrip().startswith("#")]
    if not ids:
        raise ConfigError(f"Empty task list: {path}")
    return ids


def first_batch(base: Path, spec: dict) -> list[str]:
    return read_ids(base / spec["dataset_root"] / "first-batch/tasks.txt")


def pinned_image(root: Path, image: str) -> str:
    path = root / "first-batch/pulled-images.tsv"
    with path.open(encoding="utf-8") as stream:
        matches = [row["repo_digests"] for row in csv.DictReader(stream, delimiter="\t") if row["image"] == image]
    name = image.rsplit(":", 1)[0]
    if len(matches) != 1 or not re.fullmatch(re.escape(name) + "@sha256:[0-9a-f]{64}", matches[0]):
        raise ConfigError(f"Expected a unique pinned Docker digest for {image} in {path}")
    return matches[0]
