"""Adapter for an external mini-SWE-agent checkout."""
from pathlib import Path
import json
import subprocess
import tomllib

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.config import HarnessConfig, ModelProfile


class MiniSweAgentAdapter:
    harness_id = "mini-swe-agent"
    task_container_role = "mini-swe-task"

    def inspect_source(self, path: Path) -> HarnessSource:
        path = path.resolve()
        project_file = path / "pyproject.toml"
        lock_file = path / "uv.lock"
        default_config = path / "src/minisweagent/config/mini.yaml"
        if not project_file.is_file() or not lock_file.is_file() or not default_config.is_file():
            raise ConfigError(
                f"{path} is not a locked mini-SWE-agent source checkout (expected pyproject.toml, uv.lock, and src/minisweagent/config/mini.yaml)"
            )
        try:
            project = tomllib.loads(project_file.read_text(encoding="utf-8"))["project"]
        except (OSError, KeyError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"Cannot read mini-SWE-agent project metadata: {exc}") from exc
        if project.get("name") != "mini-swe-agent":
            raise ConfigError(f"Expected mini-swe-agent source at {path}")
        command = subprocess.run(
            ("uv", "run", "--project", str(path), "--locked", "--no-sync", "python", "-c",
             "import importlib.metadata as m; print(m.version('mini-swe-agent'))"),
            cwd=path, capture_output=True, text=True, timeout=30, check=False,
        )
        if command.returncode:
            raise ConfigError(
                "mini-SWE-agent is not ready in its external checkout. Run uv sync --locked there, then retry. "
                + command.stderr.strip()[-600:]
            )
        revision = subprocess.run(
            ("git", "-C", str(path), "rev-parse", "HEAD"), capture_output=True, text=True, check=False,
        ).stdout.strip()
        if not revision:
            raise ConfigError(f"Cannot identify the mini-SWE-agent Git revision at {path}")
        worktree = subprocess.run(
            ("git", "-C", str(path), "diff", "--ignore-space-at-eol", "--quiet"),
            capture_output=True, check=False,
        ).returncode != 0
        staged = subprocess.run(
            ("git", "-C", str(path), "diff", "--cached", "--ignore-space-at-eol", "--quiet"),
            capture_output=True, check=False,
        ).returncode != 0
        return HarnessSource(path, command.stdout.strip(), revision, worktree or staged, default_config)

    def render_config(self, template: Path, *, workspace: Path, runtime_dir: Path, run_id: str,
                      config: HarnessConfig) -> str:
        try:
            source = template.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"Cannot read project agent config {template}: {exc}") from exc
        values = {
            "__ENVIRONMENT_IMAGE__": json.dumps(config.environment_image),
            "__TRAJECTORY_PATH__": json.dumps(str(runtime_dir / "trajectory.json")),
            "__WORKSPACE_PATH__": json.dumps(str(workspace)),
            "__DOCKER_MOUNT__": json.dumps(f"type=bind,source={workspace},target=/workspace"),
            "__RUN_ID__": run_id,
            "__CPU_QUOTA__": json.dumps(str(config.resources.cpu_millis * 100)),
            "__MEMORY_BYTES__": json.dumps(str(config.resources.memory_mib * 1024 * 1024)),
            "__MEMORY_AND_SWAP_BYTES__": json.dumps(str(
                (config.resources.memory_mib + config.resources.swap_mib) * 1024 * 1024
            )),
            "__PIDS_MAX__": json.dumps(str(config.resources.pids_max)),
            "__TASK_TIMEOUT__": str(config.task_timeout_s),
            "__MODEL_COST_LIMIT__": str(config.model_cost_limit),
            "__MODEL_STEP_LIMIT__": str(config.model_step_limit),
        }
        for key, value in values.items():
            source = source.replace(key, value)
        if "__" in source:
            raise ConfigError("Unresolved placeholder remains in project mini.yaml")
        if "forward_env: []" not in source:
            raise ConfigError("Mini-SWE DockerEnvironment must keep forward_env empty")
        return source

    def build_command(self, source: HarnessSource, *, task: str, model: str,
                      config_path: Path, cost_limit: float) -> tuple[str, ...]:
        return (
            "uv", "run", "--project", str(source.path), "--locked", "--no-sync", "mini",
            "--task", task, "--model", model, "--yolo", "--exit-immediately",
            "--cost-limit", str(cost_limit), "--output", str(config_path.parent / "trajectory.json"),
            "--config", str(source.default_config), "--config", str(config_path),
        )

    def build_environment(self, *, base_env: dict[str, str], runtime_dir: Path,
                          config_path: Path, model_name: str, profile: ModelProfile,
                          api_key: str) -> dict[str, str]:
        return {
            **base_env,
            "HOME": str(runtime_dir),
            "XDG_CONFIG_HOME": str(runtime_dir / "xdg-config"),
            "XDG_CACHE_HOME": str(runtime_dir / "xdg-cache"),
            "UV_CACHE_DIR": str(runtime_dir / "uv-cache"),
            "MSWEA_CONFIGURED": "true",
            "MSWEA_GLOBAL_CONFIG_DIR": str(runtime_dir / "global"),
            "MSWEA_MODEL_NAME": model_name,
            "MSWEA_MINI_CONFIG_PATH": str(config_path),
            profile.litellm_api_key_env: api_key,
        }

    def native_artifacts(self, workspace: Path, runtime_dir: Path) -> dict[str, Path]:
        return {"trajectory.json": runtime_dir / "trajectory.json"}
