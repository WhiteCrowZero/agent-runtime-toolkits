"""Launch the OpenHands SDK with the Python environment from its checkout."""

import json
import math
import os
from pathlib import Path
import tomllib

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.harnesses.docker_task import docker_task


class OpenHandsAdapter:
    harness_id = "openhands"
    task_container_role = "openhands-task"
    observes_model = True
    observes_tools = True

    def inspect_source(self, path: Path) -> HarnessSource:
        path = path.resolve()
        metadata = path / "openhands-sdk/pyproject.toml"
        try:
            project = tomllib.loads(metadata.read_text(encoding="utf-8"))["project"]
            version = project["version"]
            if project["name"] != "openhands-sdk" or not isinstance(version, str) or not version:
                raise ValueError("unexpected project name or version")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ConfigError(f"Invalid OpenHands SDK checkout at {path}: {exc}") from exc
        python = path / ".venv/bin/python"
        if not python.is_file() or not os.access(python, os.X_OK):
            raise ConfigError(f"Missing OpenHands SDK interpreter: {python}")
        if not (path / "openhands-sdk/openhands/sdk/__init__.py").is_file():
            raise ConfigError(f"Missing OpenHands SDK source at {path}")
        return HarnessSource(path, version, metadata)

    def render_config(self, template: Path, *, workspace: Path, runtime_dir: Path, run_id: str,
                      config: HarnessConfig, container_cwd: str | None = None) -> str:
        prices = {"input_cost_per_token", "output_cost_per_token"}
        try:
            models = json.loads(template.read_bytes())
            for profile in config.model_profiles.values():
                entry = models[profile.model_name]
                if not isinstance(entry, dict) or set(entry) != prices | {"base_url"}:
                    raise ValueError("expected base_url and input/output token prices")
                if not isinstance(entry["base_url"], str) or not entry["base_url"].startswith(("http://", "https://")):
                    raise ValueError("invalid model endpoint")
                if any(type(entry[k]) not in (float, int) or not math.isfinite(entry[k]) or entry[k] <= 0
                       for k in prices):
                    raise ValueError("invalid token price")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise ConfigError(f"Invalid OpenHands model configuration at {template}: {exc}") from exc
        task = docker_task(config, workspace, runtime_dir, run_id, self.task_container_role, container_cwd)
        return json.dumps({"models": {p.model_name: models[p.model_name] for p in config.model_profiles.values()},
                           **task}, indent=2)

    def build_command(self, source: HarnessSource, *, task: str, model: str,
                      config_path: Path, cost_limit: float) -> tuple[str, ...]:
        return (str(source.path / ".venv/bin/python"), "-P", "-m",
                "agent_runtime_toolkits.harnesses.openhands_bridge", str(config_path), model, str(cost_limit), task)

    def build_environment(self, *, base_env: dict[str, str], runtime_dir: Path, config_path: Path,
                          model_name: str, api_key_env: str, api_key: str) -> dict[str, str]:
        return {
            **base_env, "HOME": str(runtime_dir), "TMPDIR": str(runtime_dir),
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]), "PYTHONDONTWRITEBYTECODE": "1",
            "OPENHANDS_SUPPRESS_BANNER": "1", "LITELLM_LOCAL_MODEL_COST_MAP": "True", "ART_OPENHANDS_KEY": api_key,
        }

    def native_artifacts(self, workspace: Path, runtime_dir: Path) -> dict[str, Path]:
        return {name: runtime_dir / name for name in ("exit.json", "events.jsonl")}

    def exit_status(self, native: Path) -> str | None:
        try:
            status = json.loads((native / "exit.json").read_bytes())["status"]
            return status if isinstance(status, str) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None
