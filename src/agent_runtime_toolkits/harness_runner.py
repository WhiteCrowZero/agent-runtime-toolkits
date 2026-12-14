"""Compatibility entry points for individual external Harness runs."""
from pathlib import Path
from typing import Any

from agent_runtime_toolkits.executor import run_task
from agent_runtime_toolkits.harnesses.config import load_harness_config
from agent_runtime_toolkits.tasks import resolve_task


def run_harness(config_path: Path, data_root: Path, *, task: str | None = None, workspace: Path | None = None,
                harness_path: Path | None = None, expected_file: str | None = None,
                expected_content: str | None = None, task_config: Path | None = None,
                task_id: str | None = None) -> dict[str, Any]:
    # 读取、记录配置
    resolved = resolve_task(load_harness_config(config_path), task_config=task_config, task_id=task_id, task=task, workspace=workspace,
                            expected_file=expected_file, expected_content=expected_content)
    return run_task(resolved, data_root, workspace=workspace, harness_path=harness_path)
