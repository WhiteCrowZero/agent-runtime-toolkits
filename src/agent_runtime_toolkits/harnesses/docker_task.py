"""Translate a common environment request to SDK-specific configuration."""
from pathlib import Path

from agent_runtime_toolkits.harnesses.base import COLLECTION_READY_FILE
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.runtimes.environment import EnvironmentRequest


def environment_request(config: HarnessConfig, workspace: Path, run_id: str, role: str,
                        container_cwd: str | None) -> EnvironmentRequest:
    return EnvironmentRequest(config.environment_image, container_cwd or "/workspace",
                              None if container_cwd else workspace, run_id, role, config.resources, config.allow_internet)


def docker_task(config: HarnessConfig, workspace: Path, runtime_dir: Path, run_id: str,
                role: str, container_cwd: str | None) -> dict:
    request = environment_request(config, workspace, run_id, role, container_cwd)
    return {
        "image": request.image, "dockerArgs": request.docker_args,
        "cwd": request.cwd, "ready": str(runtime_dir / COLLECTION_READY_FILE),
        "stepLimit": config.model_step_limit, "timeout": config.task_timeout_s,
    }
