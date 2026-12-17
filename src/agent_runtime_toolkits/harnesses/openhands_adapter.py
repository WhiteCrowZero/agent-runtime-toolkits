"""Launch the OpenHands SDK with the Python environment from its checkout."""

import json
import os
from pathlib import Path
import tomllib

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.harnesses.model import GLM_CONTEXT, GLM_OPTIONS, GLM_OUTPUT, MAX_RETRIES, ModelConfig
from agent_runtime_toolkits.harnesses.docker_task import docker_task


class OpenHandsAdapter:
    harness_id = "openhands"
    config_suffix = ".json"
    task_container_role = "openhands-task"
    capabilities = frozenset(("docker", "shell"))
    streaming = True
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

    def render_config(self, model: ModelConfig, *, workspace: Path, runtime_dir: Path, run_id: str,
                      config: HarnessConfig, container_cwd: str | None = None) -> str:
        # SDK RetryMixin uses stop_after_attempt, including the first call.
        settings = {"base_url": model.base_url, **model.token_prices, "stream": True,
                    "num_retries": MAX_RETRIES + 1}
        if model.glm_flash:
            settings.update(max_input_tokens=GLM_CONTEXT, max_output_tokens=GLM_OUTPUT,
                            litellm_extra_body=GLM_OPTIONS)
        if config.request_timeout_s is not None:
            settings["timeout"] = min(config.request_timeout_s, config.task_timeout_s)
        task = docker_task(config, workspace, runtime_dir, run_id, self.task_container_role, container_cwd)
        return json.dumps({"llm": settings, **task}, indent=2)

    def build_command(self, source: HarnessSource, *, task: str, model: str,
                      config_path: Path, cost_limit: float | None) -> tuple[str, ...]:
        return (str(source.path / ".venv/bin/python"), "-P", "-m",
                "agent_runtime_toolkits.harnesses.openhands_bridge", str(config_path), model, json.dumps(cost_limit), task)

    def build_environment(self, *, base_env: dict[str, str], runtime_dir: Path, config_path: Path,
                          model_name: str, api_key: str) -> dict[str, str]:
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
