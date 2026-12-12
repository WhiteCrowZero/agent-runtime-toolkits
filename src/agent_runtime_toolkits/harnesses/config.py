"""Project-owned experiment settings for external Harnesses."""

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib
from typing import Any

from agent_runtime_toolkits.config import ConfigError, Resources, validate_id

_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*\Z")
_ROOT_FIELDS = {
    "schema_version", "experiment_id", "harness_id", "source_path", "agent_config",
    "workspace_root", "environment_image", "task_timeout_s", "collection_interval_ms",
    "model_cost_limit", "model_step_limit", "resources", "model_profiles", "smoke",
}
_RESOURCE_FIELDS = {"cpu_millis", "memory_mib", "swap_mib", "pids_max"}


@dataclass(frozen=True, slots=True)
class ModelProfile:
    selector_env: str
    model_name: str
    api_key_env: str

    @property
    def litellm_api_key_env(self) -> str:
        return self.api_key_env


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    path: Path
    experiment_id: str
    harness_id: str
    source_path: Path
    agent_config: Path
    workspace_root: Path
    environment_image: str
    task_timeout_s: int
    collection_interval_ms: int
    model_cost_limit: float
    model_step_limit: int
    resources: Resources
    model_profiles: dict[str, ModelProfile]
    smoke: dict[str, str]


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


def load_harness_config(path: Path) -> HarnessConfig:
    """加载项目内特定harness config"""
    path = path.resolve()
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Cannot read Harness config {path}: {exc}") from exc
    unknown = document.keys() - _ROOT_FIELDS
    missing = _ROOT_FIELDS - document.keys()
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
    profiles_doc = document["model_profiles"]
    if not isinstance(profiles_doc, dict) or not profiles_doc:
        raise ConfigError("model_profiles must contain at least one provider profile")
    profiles: dict[str, ModelProfile] = {}
    for selector, raw in profiles_doc.items():
        if not isinstance(selector, str) or not _ENV_NAME.fullmatch(selector):
            raise ConfigError(f"Invalid model profile selector: {selector!r}")
        field = "api_key_env" if isinstance(raw, dict) and "api_key_env" in raw else "litellm_api_key_env"
        row = _table(raw, f"model_profiles.{selector}", {"model_name", field})
        if not all(isinstance(row[key], str) and row[key] for key in row):
            raise ConfigError(f"model_profiles.{selector} values must be non-empty strings")
        if not _ENV_NAME.fullmatch(row[field]):
            raise ConfigError(f"Invalid key environment name for {selector}")
        profiles[selector] = ModelProfile(selector, row["model_name"], row[field])
    smoke = _table(document["smoke"], "smoke", {"task", "expected_file", "expected_content"})
    if not all(isinstance(value, str) and value for value in smoke.values()):
        raise ConfigError("smoke values must be non-empty strings")
    cost = document["model_cost_limit"]
    if type(cost) not in (int, float) or cost <= 0:
        raise ConfigError("model_cost_limit must be a positive number")
    image = document["environment_image"]
    if not isinstance(image, str) or not image:
        raise ConfigError("environment_image must be a non-empty image reference")
    return HarnessConfig(
        path=path, experiment_id=experiment_id, harness_id=harness_id,
        source_path=resolve(document["source_path"], "source_path"),
        agent_config=resolve(document["agent_config"], "agent_config"),
        workspace_root=resolve(document["workspace_root"], "workspace_root"),
        environment_image=image,
        task_timeout_s=_positive_int(document["task_timeout_s"], "task_timeout_s"),
        collection_interval_ms=_positive_int(document["collection_interval_ms"], "collection_interval_ms"),
        model_cost_limit=float(cost),
        model_step_limit=_positive_int(document["model_step_limit"], "model_step_limit"),
        resources=Resources(**resource_values), model_profiles=profiles,
        smoke={key: value for key, value in smoke.items()},
    )
