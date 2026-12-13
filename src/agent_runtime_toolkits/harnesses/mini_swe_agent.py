"""Adapter for an external mini-SWE-agent checkout."""
from pathlib import Path
import ast
import json

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.base import COLLECTION_READY_FILE, HarnessSource
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.harnesses.model import ModelConfig


class MiniSweAgentAdapter:
    harness_id = "mini-swe-agent"
    task_container_role = "mini-swe-task"
    observes_model = True
    observes_tools = True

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
            version_source = (path / "src/minisweagent/__init__.py").read_text(encoding="utf-8")
            version_module = ast.parse(version_source)
        except (OSError, UnicodeError, SyntaxError) as exc:
            raise ConfigError(f"Cannot read mini-SWE-agent source version: {exc}") from exc
        version = next((
            node.value.value
            for node in version_module.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets)
            and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
        ), None)
        if not version:
            raise ConfigError(f"Cannot determine mini-SWE-agent version from {path}/src/minisweagent/__init__.py")
        return HarnessSource(path, version, default_config)

    def render_config(self, model: ModelConfig, *, workspace: Path, runtime_dir: Path, run_id: str,
                      config: HarnessConfig, container_cwd: str | None = None) -> str:
        template = config.agent_config
        if template is None:
            raise ConfigError("Mini-SWE requires an agent_config template")
        try:
            source = template.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"Cannot read project agent config {template}: {exc}") from exc
        mount = json.dumps(f"type=bind,source={workspace},target=/workspace")
        values = {
            "__TASK_CWD__": json.dumps(container_cwd or "/workspace"),
            "__WORKSPACE_ARGS__": "" if container_cwd else f'- "--mount"\n    - {mount}',
            "__ENVIRONMENT_IMAGE__": json.dumps(config.environment_image),
            "__TRAJECTORY_PATH__": json.dumps(str(runtime_dir / "trajectory.json")),
            "__WORKSPACE_PATH__": json.dumps(str(workspace)),
            "__DOCKER_MOUNT__": mount,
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
            "__TOKEN_PRICES__": json.dumps(model.token_prices),
        }
        if "__API_BASE__" not in source or "__TOKEN_PRICES__" not in source:
            raise ConfigError("Mini-SWE overlay must use the shared endpoint and token prices")
        for key, value in values.items():
            source = source.replace(key, value)
        if "__" in source.replace("__API_BASE__", ""):
            raise ConfigError("Unresolved placeholder remains in project mini.yaml")
        if "forward_env: []" not in source:
            raise ConfigError("Mini-SWE DockerEnvironment must keep forward_env empty")
        return source.replace("__API_BASE__", json.dumps(model.base_url))

    def build_command(self, source: HarnessSource, *, task: str, model: str,
                      config_path: Path, cost_limit: float) -> tuple[str, ...]:
        bootstrap = (
            "import runpy, sys; "
            f"sys.path[:0] = {json.dumps([str(source.path / 'src'), str(Path(__file__).resolve().parents[2])])}; "
            "sys.argv[0] = 'mini'; "
            "runpy.run_module('minisweagent.run.mini', run_name='__main__')"
        )
        return (
            "uv", "run", "--project", str(source.path), "--locked", "--no-sync",
            "python", "-c", bootstrap,
            "--task", task, "--model", "openai/" + model, "--yolo", "--exit-immediately",
            "--cost-limit", str(cost_limit), "--output", str(config_path.parent / "trajectory.json"),
            "--config", str(source.default_config), "--config", str(config_path),
            "--environment-class", "agent_runtime_toolkits.harnesses.mini_swe_environment.ObservedDockerEnvironment",
            "--config", f"environment.collection_ready_file={json.dumps(str(config_path.parent / COLLECTION_READY_FILE))}",
        )

    def build_environment(self, *, base_env: dict[str, str], runtime_dir: Path,
                          config_path: Path, model_name: str, api_key: str) -> dict[str, str]:
        return {
            **base_env,
            "HOME": str(runtime_dir),
            "XDG_CONFIG_HOME": str(runtime_dir / "xdg-config"),
            "XDG_CACHE_HOME": str(runtime_dir / "xdg-cache"),
            "UV_CACHE_DIR": str(runtime_dir / "uv-cache"),
            "MSWEA_CONFIGURED": "true",
            "MSWEA_GLOBAL_CONFIG_DIR": str(runtime_dir / "global"),
            "MSWEA_MODEL_NAME": "openai/" + model_name,
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "MSWEA_MINI_CONFIG_PATH": str(config_path),
            "OPENAI_API_KEY": api_key,
        }

    def exit_status(self, native: Path) -> str | None:
        try:
            status = json.loads((native / "trajectory.json").read_bytes())["info"]["exit_status"]
            return status if isinstance(status, str) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def native_artifacts(self, workspace: Path, runtime_dir: Path) -> dict[str, Path]:
        return {"trajectory.json": runtime_dir / "trajectory.json"}
