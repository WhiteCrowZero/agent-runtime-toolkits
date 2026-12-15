"""Run a local Terminal-Bench 2.1 task and retain the final workspace."""

from hashlib import sha256
from pathlib import Path
import re
import tomllib

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.runtimes.environment import export_file
from .base import TaskSpec, first_batch, pinned_image


def fields(spec: dict) -> set[str]:
    return {"task_dir", "image_digest", "sha256"} if "task_dir" in spec else {"dataset_root"}


def list_tasks(base: Path, spec: dict) -> list[str]:
    return [spec["task_id"]] if "task_dir" in spec else first_batch(base, spec)


def load_task(base: Path, spec: dict) -> TaskSpec:
    task_id = spec["task_id"]
    if "task_dir" in spec:
        directory = (base / spec["task_dir"]).resolve()
    else:
        root = (base / spec["dataset_root"]).resolve()
        directory = root / "terminal-bench-2-1" / task_id
    files = {name: (directory / name).read_bytes() for name in ("task.toml", "instruction.md")}
    definition = tomllib.loads(files["task.toml"].decode())
    env = definition["environment"]
    if definition["task"]["name"] != f"terminal-bench/{task_id}" or env.get("gpus", 0) or env.get("mcp_servers"):
        raise ConfigError(f"Unexpected task identity or unsupported environment for {task_id}")
    if "task_dir" in spec:
        if {k: sha256(data).hexdigest() for k, data in files.items()} != spec["sha256"]:
            raise ConfigError("TB2.1 task files differ from the pinned SHA-256 values")
        if not re.fullmatch("sha256:[0-9a-f]{64}", spec["image_digest"]):
            raise ConfigError("Invalid Docker image digest")
        image = env["docker_image"].rsplit(":", 1)[0] + "@" + spec["image_digest"]
    else:
        image = pinned_image(root, env["docker_image"])
    cwd = "/app/personal-site" if task_id == "fix-git" else "/app"
    return TaskSpec(spec["dataset"], task_id, files["instruction.md"].decode(), image, cwd, files,
                    min(spec["task_timeout_s"], int(definition["agent"]["timeout_sec"])),
                    "summary_csv" if task_id == "log-summary-date-ranges" else "app_tar",
                    "tb21_log_summary" if task_id == "log-summary-date-ranges" else None,
                    metadata={"instruction_source": "task/instruction.md"},
                    resource_overrides={"cpu_millis": 1000 * env["cpus"], "memory_mib": env["memory_mb"]})


def save_submission(container: str, archive: RunArchive) -> None:
    # Stream untrusted container files as tar. Never extract them on the host.
    if archive._read_json("inputs.json")["task_id"] == "log-summary-date-ranges":
        # Bound missing, symlink and oversized answers without moving the input logs.
        export_file(container, archive.path / "submission/summary.csv", cwd="/app",
                    command=("sh", "-ec", "if [ -f summary.csv ] && [ ! -L summary.csv ]; then head -c 65537 summary.csv; fi"))
        return
    paths = {"app.tar": "/app"}
    if archive._read_json("inputs.json")["task_id"] == "build-pmars":
        paths["local-bin.tar"] = "/usr/local/bin"
    for name, source in paths.items():
        export_file(container, archive.path / "submission" / name, source=source)
