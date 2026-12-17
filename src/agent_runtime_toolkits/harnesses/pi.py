"""Run the Pi Coding Agent SDK from an external TypeScript checkout."""

import json
from pathlib import Path
import shutil

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.docker_task import docker_task
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.harnesses.model import GLM_CONTEXT, GLM_OPTIONS, GLM_OUTPUT, MAX_RETRIES, ModelConfig


class PiAdapter:
    harness_id = "pi"
    config_suffix = ".json"
    task_container_role = "pi-task"
    capabilities = frozenset(("docker", "shell", "file"))
    streaming = True
    observes_model = True
    observes_tools = True

    def inspect_source(self, path: Path) -> HarnessSource:
        path = path.resolve()
        package = path / "packages/coding-agent"
        try:
            metadata = json.loads((package / "package.json").read_bytes())
            version = metadata["version"]
            if metadata["name"] != "@earendil-works/pi-coding-agent" or not isinstance(version, str):
                raise ValueError("unexpected package name or version")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ConfigError(f"Invalid Pi checkout at {path}: {exc}") from exc
        for name in ("tsconfig.json", "package-lock.json", "packages/coding-agent/src/index.ts",
                     "packages/coding-agent/src/core/http-dispatcher.ts",
                     "node_modules/tsx/package.json"):
            if not (path / name).is_file():
                raise ConfigError(f"Pi checkout is missing {path / name}")
        if not shutil.which("node"):
            raise ConfigError("Pi requires Node.js on PATH")
        return HarnessSource(path, version, path / "tsconfig.json")

    def render_config(self, model: ModelConfig, *, workspace: Path, runtime_dir: Path, run_id: str,
                      config: HarnessConfig, container_cwd: str | None = None) -> str:
        compat = {"supportsStore": False, "supportsDeveloperRole": False,
                  "supportsReasoningEffort": False, "supportsUsageInStreaming": True,
                  "maxTokensField": "max_tokens"}
        if model.protocol in ("bigmodel", "deepseek"):
            compat.update(requiresReasoningContentOnAssistantMessages=True,
                          thinkingFormat="zai" if model.protocol == "bigmodel" else "deepseek")
        spec = {"id": model.name, "reasoning": model.protocol in ("bigmodel", "deepseek"),
                "cost": {"input": model.input_per_million, "output": model.output_per_million,
                         "cacheRead": model.input_per_million, "cacheWrite": model.input_per_million}}
        if model.glm_flash:
            spec.update(contextWindow=GLM_CONTEXT, maxTokens=GLM_OUTPUT)
        if config.max_output_tokens is not None:
            spec["maxTokens"] = config.max_output_tokens
        provider = {"baseUrl": model.base_url, "api": "openai-completions", "apiKey": "$ART_PI_KEY",
                    "compat": compat, "models": [spec]}
        task = docker_task(config, workspace, runtime_dir, run_id, self.task_container_role, container_cwd)
        task.update(maxRetries=MAX_RETRIES, requestOptions=GLM_OPTIONS if model.glm_flash else {})
        return json.dumps({"providers": {"toolkit": provider}, **task}, indent=2)

    def build_command(self, source: HarnessSource, *, task: str, model: str,
                      config_path: Path, cost_limit: float | None) -> tuple[str, ...]:
        return ("node", "--import", "tsx", str(Path(__file__).with_suffix(".mjs")),
                str(config_path), model, json.dumps(cost_limit), task)

    def build_environment(self, *, base_env: dict[str, str], runtime_dir: Path,
                          config_path: Path, model_name: str, api_key: str) -> dict[str, str]:
        return {
            **base_env, "HOME": str(runtime_dir), "TMPDIR": str(runtime_dir), "TSX_DISABLE_CACHE": "1",
            "PI_CODING_AGENT_DIR": str(runtime_dir / "global"), "PI_OFFLINE": "1", "ART_PI_KEY": api_key,
        }

    def native_artifacts(self, workspace: Path, runtime_dir: Path) -> dict[str, Path]:
        return {name: runtime_dir / name for name in ("exit.json", "session.jsonl")}

    def exit_status(self, native: Path) -> str | None:
        try:
            status = json.loads((native / "exit.json").read_bytes())["status"]
            return status if isinstance(status, str) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None
