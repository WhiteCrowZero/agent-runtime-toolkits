"""Compatibility entry points for individual external Harness runs."""
from dataclasses import replace
from pathlib import Path
from typing import Any

from agent_runtime_toolkits.collectors.session import PROFILES
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.executor import run_task
from agent_runtime_toolkits.planner import plan_single
from agent_runtime_toolkits.replay.chat import ChatSession


def run_harness(config_path: Path, data_root: Path, *, task: str | None = None, workspace: Path | None = None,
                harness_path: Path | None = None, expected_file: str | None = None,
                expected_content: str | None = None, task_config: Path | None = None,
                task_id: str | None = None, model_mode="online", recording=None, timing="immediate",
                profile=None, interval_ms=None) -> dict[str, Any]:
    resolved = plan_single(config_path, task_config=task_config, task_id=task_id, task=task, workspace=workspace,
                            expected_file=expected_file, expected_content=expected_content)
    config = resolved.config
    if interval_ms is not None and interval_ms <= 0:
        raise ConfigError("Interval must be positive")
    if profile is not None and profile not in PROFILES:
        raise ConfigError("Invalid collection profile")
    resolved = replace(resolved, config=replace(config, collection_profile=profile or config.collection_profile,
                                                collection_interval_ms=interval_ms or config.collection_interval_ms))
    return run_task(resolved, data_root, workspace=workspace, harness_path=harness_path,
                    chat=ChatSession(model_mode, recording, timing))
