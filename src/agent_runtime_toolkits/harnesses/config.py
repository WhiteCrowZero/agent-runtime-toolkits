"""Project-owned experiment settings for external Harnesses."""

from dataclasses import dataclass
from pathlib import Path
import tomllib
import math
import os
from typing import Any

from agent_runtime_toolkits.collectors.scope import validate_scope
from agent_runtime_toolkits.config import ConfigError, Resources, validate_id
from agent_runtime_toolkits.harnesses.model import MAX_RETRIES

_ROOT_FIELDS = {
    "schema_version", "experiment_id", "harness_id", "source_path",
    "workspace_root", "environment_image", "task_timeout_s", "collection_interval_ms",
    "model_cost_limit", "model_step_limit", "resources", "smoke",
}
_RESOURCE_FIELDS = {"cpu_millis", "memory_mib", "swap_mib", "pids_max"}


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    path: Path
    experiment_id: str
    harness_id: str
    source_path: Path
    workspace_root: Path
    environment_image: str
    task_timeout_s: int
    collection_interval_ms: int
    model_cost_limit: float | None
    model_step_limit: int | None
    resources: Resources
    smoke: dict[str, str]

    harness_cgroup: dict | None = None
    collection_profile: str = "standard"
    observe_plugin: bool = True
    allow_internet: bool = False
    request_timeout_s: int | None = None
    max_output_tokens: int | None = None

    @property
    def runtime_policy(self) -> dict:
        return {
            "harness_cgroup": self.harness_cgroup,
            "task_timeout_s": self.task_timeout_s,
            "model_step_limit": self.model_step_limit,
            "model_cost_limit": self.model_cost_limit,
            "network": "bridge" if self.allow_internet else "none",
            "max_retries": MAX_RETRIES if self.harness_id in ("pi", "openhands") else None,
        }

    @property
    def project_root(self) -> Path:
        # Harness TOML files live in <project>/configs/harnesses/.
        return self.path.parents[2]


def _table(value: Any, name: str, fields: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a TOML table")
    missing, unknown = fields - value.keys(), value.keys() - fields
    if missing:
        raise ConfigError(f"{name} missing fields: {', '.join(sorted(missing))}")
    if unknown:
        raise ConfigError(f"{name} has unknown fields: {', '.join(sorted(unknown))}")
    return value


def _positive_int(value: Any, name: str, *, allow_zero: bool = False) -> int:
    minimum = 0 if allow_zero else 1
    if type(value) is not int or value < minimum:
        raise ConfigError(f"{name} must be an integer >= {minimum}")
    return value


def cost_limit(value) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ConfigError("model_cost_limit must be a positive finite number")
    return float(value)


def load_harness_config(path: Path) -> HarnessConfig:
    """加载项目内特定harness config"""
    path = path.resolve()
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Cannot read Harness config {path}: {exc}") from exc
    scope = document.pop("harness_cgroup", None)
    # The transient systemd parent changes each run. Never override a configured path.
    if "ART_CGROUP_PARENT" in os.environ and (scope is None or isinstance(scope, dict)):
        scope = {"parent": os.environ["ART_CGROUP_PARENT"], **(scope or {})}
    if scope is not None:
        scope = validate_scope(scope)
    plugin = document.pop("observe_plugin", True)
    if type(plugin) is not bool:
        raise ConfigError("observe_plugin must be boolean")
    profile = document.pop("collection_profile", "standard")
    if profile not in ("off", "light", "basic", "standard", "diagnostic"):
        raise ConfigError("Invalid collection_profile")
    # Only accept limits the selected adapter can enforce.
    limits = {}
    for harness, name in (("openhands", "request_timeout_s"), ("pi", "max_output_tokens")):
        if document.get("harness_id") == harness and name in document:
            limits[name] = _positive_int(document.pop(name), name)
    unknown = document.keys() - _ROOT_FIELDS
    missing = _ROOT_FIELDS - document.keys()
    if document.get("harness_id") in ("pi", "openhands"):
        missing -= {"model_cost_limit", "model_step_limit"}
    if missing:
        raise ConfigError(f"Harness config missing fields: {', '.join(sorted(missing))}")
    if unknown:
        raise ConfigError(f"Harness config has unknown fields: {', '.join(sorted(unknown))}")
    if document["schema_version"] != 1:
        raise ConfigError("Unsupported Harness config schema_version")
    experiment_id = validate_id(document["experiment_id"], "experiment_id")
    harness_id = document["harness_id"]
    if not isinstance(harness_id, str) or not harness_id:
        raise ConfigError("harness_id must be a non-empty string")

    def resolve(value: Any, name: str) -> Path:
        if not isinstance(value, str) or not value:
            raise ConfigError(f"{name} must be a non-empty path")
        candidate = Path(value).expanduser()
        return candidate.resolve() if candidate.is_absolute() else (path.parent / candidate).resolve()

    # 加载限制资源配置
    resources = _table(document["resources"], "resources", _RESOURCE_FIELDS)
    resource_values = {
        key: _positive_int(resources[key], f"resources.{key}", allow_zero=(key == "swap_mib"))
        for key in _RESOURCE_FIELDS
    }
    smoke = _table(document["smoke"], "smoke", {"task", "expected_file", "expected_content"})
    if not all(isinstance(value, str) and value for value in smoke.values()):
        raise ConfigError("smoke values must be non-empty strings")
    cost = cost_limit(document.get("model_cost_limit"))
    image = document["environment_image"]
    if not isinstance(image, str) or not image:
        raise ConfigError("environment_image must be a non-empty image reference")
    return HarnessConfig(
        harness_cgroup=scope, collection_profile=profile, observe_plugin=plugin, path=path, experiment_id=experiment_id, harness_id=harness_id,
        source_path=resolve(document["source_path"], "source_path"),
        workspace_root=resolve(document["workspace_root"], "workspace_root"),
        environment_image=image,
        task_timeout_s=_positive_int(document["task_timeout_s"], "task_timeout_s"),
        collection_interval_ms=_positive_int(document["collection_interval_ms"], "collection_interval_ms"),
        model_cost_limit=cost,
        model_step_limit=_positive_int(document["model_step_limit"], "model_step_limit") if "model_step_limit" in document else None,
        resources=Resources(**resource_values),
        smoke={key: value for key, value in smoke.items()},
        **limits,
    )
