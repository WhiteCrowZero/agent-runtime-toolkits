from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re
import tomllib
from typing import Any


class ConfigError(ValueError):
    """The experiment configuration is invalid."""


_RESERVED_NAMES = {"con", "prn", "aux", "nul"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(10)
}


def validate_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ConfigError(f"{name} must be a lowercase experiment identifier")
    if value in _RESERVED_NAMES:
        raise ConfigError(f"{name} is a reserved path name")
    return value


def _check_fields(table: Any, name: str, fields: set[str]) -> dict[str, Any]:
    if not isinstance(table, dict):
        raise ConfigError(f"{name} must be a table")
    missing = fields - table.keys()
    unknown = table.keys() - fields
    if missing:
        raise ConfigError(f"{name} missing fields: {', '.join(sorted(missing))}")
    if unknown:
        raise ConfigError(f"{name} unknown fields: {', '.join(sorted(unknown))}")
    return table


def _integer(value: Any, name: str, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        raise ConfigError(f"{name} must be an integer >= {minimum}")
    return value


def _choice(value: Any, name: str, choices: tuple[str, ...]) -> str:
    if value not in choices:
        raise ConfigError(f"{name} must be one of: {', '.join(choices)}")
    return value


@dataclass(frozen=True, slots=True)
class Resources:
    cpu_millis: int
    memory_mib: int
    swap_mib: int
    pids_max: int


@dataclass(frozen=True, slots=True)
class Collection:
    profile: str
    interval_ms: int
    content: str


@dataclass(frozen=True, slots=True)
class Instance:
    id: str
    harness: str


@dataclass(frozen=True, slots=True)
class ExperimentConfig:
    schema_version: int
    experiment_id: str
    task_id: str
    mode: str
    timeout_s: int
    resources: Resources
    collection: Collection
    instances: tuple[Instance, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_config(path: Path) -> ExperimentConfig:
    try:
        with path.open("rb") as source:
            raw = tomllib.load(source)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    config = _check_fields(raw, "experiment", {
        "schema_version", "experiment_id", "task_id", "mode", "timeout_s",
        "resources", "collection", "instances",
    })
    version = _integer(config["schema_version"], "schema_version")
    if version != 1:
        raise ConfigError(f"Unsupported schema_version: {version}")

    resources = _check_fields(config["resources"], "resources", {
        "cpu_millis", "memory_mib", "swap_mib", "pids_max",
    })
    collection = _check_fields(config["collection"], "collection", {
        "profile", "interval_ms", "content",
    })
    instances = config["instances"]
    if not isinstance(instances, list) or len(instances) != 1:
        raise ConfigError("The scaffold accepts exactly one instance")
    instance = _check_fields(instances[0], "instances[0]", {"id", "harness"})

    return ExperimentConfig(
        schema_version=version,
        experiment_id=validate_id(config["experiment_id"], "experiment_id"),
        task_id=validate_id(config["task_id"], "task_id"),
        mode=_choice(config["mode"], "mode", ("local",)),
        timeout_s=_integer(config["timeout_s"], "timeout_s"),
        resources=Resources(
            cpu_millis=_integer(resources["cpu_millis"], "resources.cpu_millis"),
            memory_mib=_integer(resources["memory_mib"], "resources.memory_mib"),
            swap_mib=_integer(resources["swap_mib"], "resources.swap_mib", minimum=0),
            pids_max=_integer(resources["pids_max"], "resources.pids_max"),
        ),
        collection=Collection(
            profile=_choice(collection["profile"], "collection.profile", ("minimal", "basic", "diagnostic")),
            interval_ms=_integer(collection["interval_ms"], "collection.interval_ms"),
            content=_choice(collection["content"], "collection.content", ("metadata", "full")),
        ),
        instances=(Instance(
            id=validate_id(instance["id"], "instances[0].id"),
            harness=_choice(instance["harness"], "instances[0].harness", ("calibration",)),
        ),),
    )
