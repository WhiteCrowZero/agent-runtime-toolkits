"""Adapter for an external mini-SWE-agent checkout."""
from pathlib import Path
import ast
import json

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.harnesses.docker_task import docker_task
from agent_runtime_toolkits.harnesses.model import ModelConfig


class MiniSweAgentAdapter:
    harness_id = "mini-swe-agent"
    config_suffix = ".yaml"
    task_container_role = "mini-swe-task"
    capabilities = frozenset(("docker", "shell"))
    streaming = False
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
        task = docker_task(config, workspace, runtime_dir, run_id, self.task_container_role, container_cwd)
        # Mini requires a .yaml path. Its YAML loader accepts JSON syntax.
        return json.dumps({
            "model": {
                "model_class": "agent_runtime_toolkits.harnesses.mini_swe_model.ObservedLiteLLMModel",
                "model_kwargs": {"api_base": model.base_url},
                "token_prices": model.token_prices,
            },
            "agent": {
                "step_limit": task["stepLimit"],
                "cost_limit": config.model_cost_limit,
                "output_path": str(runtime_dir / "trajectory.json"),
            },
            "environment": {
                "environment_class": "agent_runtime_toolkits.harnesses.mini_swe_environment.ObservedDockerEnvironment",
                "collection_ready_file": task["ready"],
                "image": task["image"],
                "cwd": task["cwd"],
                "timeout": task["timeout"],
                "container_timeout": "1h",
                "forward_env": [],
                "env": {"PAGER": "cat", "MANPAGER": "cat", "LESS": "-R",
                        "PIP_PROGRESS_BAR": "off", "TQDM_DISABLE": "1"},
                "run_args": ["--rm", *task["dockerArgs"]],
            },
        }, indent=2)

    def build_command(self, source: HarnessSource, *, task: str, model: str,
                      config_path: Path, cost_limit: float) -> tuple[str, ...]:
        bootstrap = (
            "import sys; "
            f"sys.path[:0] = {json.dumps([str(source.path / 'src'), str(Path(__file__).resolve().parents[2])])}; "
            "sys.argv[0] = 'mini'; "
            "from agent_runtime_toolkits.collectors.boundaries import observer\n"
            "with observer.span('sdk_import'):\n"
            "    from minisweagent.run.mini import app\n"
            "    from minisweagent.agents.default import DefaultAgent\n"
            "if observer.path:\n"
            "    save = DefaultAgent.save\n"
            "    def observed_save(*args, **kwargs):\n"
            "        with observer.span('trajectory_write'):\n"
            "            return save(*args, **kwargs)\n"
            "    DefaultAgent.save = observed_save\n"
            "app()"
        )
        return (
            "uv", "run", "--project", str(source.path), "--locked", "--no-sync",
            "python", "-c", bootstrap,
            "--task", task, "--model", "openai/" + model, "--yolo", "--exit-immediately",
            "--cost-limit", str(cost_limit), "--output", str(config_path.parent / "trajectory.json"),
            "--config", str(source.default_config), "--config", str(config_path),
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
