"""Common single-container settings for SDKs hosted by the runner."""

from pathlib import Path

from agent_runtime_toolkits.harnesses.base import COLLECTION_READY_FILE
from agent_runtime_toolkits.harnesses.config import HarnessConfig


def docker_task(config: HarnessConfig, workspace: Path, runtime_dir: Path, run_id: str,
                role: str, container_cwd: str | None) -> dict:
    resources = config.resources
    args = [
        "--pull=never", "--network=none", "--cpu-period", "100000",
        "--cpu-quota", str(resources.cpu_millis * 100),
        "--memory", f"{resources.memory_mib}m",
        "--memory-swap", f"{resources.memory_mib + resources.swap_mib}m",
        "--pids-limit", str(resources.pids_max),
        "--label", f"agent-runtime-toolkits.run={run_id}",
        "--label", f"agent-runtime-toolkits.role={role}",
    ]
    if not container_cwd:
        args.extend(["--mount", f"type=bind,source={workspace},target=/workspace"])
    return {
        "image": config.environment_image, "dockerArgs": args,
        "cwd": container_cwd or "/workspace", "ready": str(runtime_dir / COLLECTION_READY_FILE),
        "stepLimit": config.model_step_limit, "timeout": config.task_timeout_s,
    }
