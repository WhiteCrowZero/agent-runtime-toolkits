"""Run the Pi Coding Agent SDK from an external TypeScript checkout."""

import json
from pathlib import Path
import shutil

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.base import COLLECTION_READY_FILE, HarnessSource
from agent_runtime_toolkits.harnesses.config import HarnessConfig


class PiAdapter:
    harness_id = "pi"
    task_container_role = "pi-task"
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

    def render_config(self, template: Path, *, workspace: Path, runtime_dir: Path, run_id: str,
                      config: HarnessConfig, container_cwd: str | None = None) -> str:
        try:
            models = json.loads(template.read_bytes())
        except (OSError, ValueError) as exc:
            raise ConfigError(f"Cannot load Pi models from {template}: {exc}") from exc
        if not isinstance(models, dict) or not isinstance(models.get("providers"), dict):
            raise ConfigError("Pi models require a providers object")
        for profile in config.model_profiles.values():
            provider, sep, model = profile.model_name.partition("/")
            if not sep or not provider or not model:
                raise ConfigError("Pi model names must use provider/model")
            entry = models["providers"].get(provider)
            if entry is not None and (not isinstance(entry, dict) or entry.get("apiKey") != "$" + profile.api_key_env):
                raise ConfigError(f"Pi provider {provider} must reference ${profile.api_key_env}")
        resources = config.resources
        args = [
            "--pull=never", "--network=none", "--cpu-period", "100000",
            "--cpu-quota", str(resources.cpu_millis * 100),
            "--memory", f"{resources.memory_mib}m",
            "--memory-swap", f"{resources.memory_mib + resources.swap_mib}m",
            "--pids-limit", str(resources.pids_max),
            "--label", f"agent-runtime-toolkits.run={run_id}",
            "--label", f"agent-runtime-toolkits.role={self.task_container_role}",
        ]
        if not container_cwd:
            args.extend(["--mount", f"type=bind,source={workspace},target=/workspace"])
        return json.dumps({
            "providers": models["providers"], "image": config.environment_image, "dockerArgs": args,
            "cwd": container_cwd or "/workspace", "ready": str(runtime_dir / COLLECTION_READY_FILE),
            "stepLimit": config.model_step_limit, "timeout": config.task_timeout_s,
        }, indent=2)

    def build_command(self, source: HarnessSource, *, task: str, model: str,
                      config_path: Path, cost_limit: float) -> tuple[str, ...]:
        return ("node", "--import", "tsx", str(Path(__file__).with_suffix(".mjs")),
                str(config_path), model, str(cost_limit), task)

    def build_environment(self, *, base_env: dict[str, str], runtime_dir: Path,
                          config_path: Path, model_name: str, api_key_env: str,
                          api_key: str) -> dict[str, str]:
        return {
            **base_env, "HOME": str(runtime_dir), "TMPDIR": str(runtime_dir), "TSX_DISABLE_CACHE": "1",
            "PI_CODING_AGENT_DIR": str(runtime_dir / "global"), "PI_OFFLINE": "1", api_key_env: api_key,
        }

    def native_artifacts(self, workspace: Path, runtime_dir: Path) -> dict[str, Path]:
        return {name: runtime_dir / name for name in ("exit.json", "session.jsonl")}

    def exit_status(self, native: Path) -> str | None:
        try:
            status = json.loads((native / "exit.json").read_bytes())["status"]
            return status if isinstance(status, str) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None
