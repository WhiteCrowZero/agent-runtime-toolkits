"""Run a local Terminal-Bench 2.1 task and retain the final workspace."""

from pathlib import Path
import re
import tomllib

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.runtimes.environment import export_file
from .base import TaskSpec, first_batch, pinned_image


# Only these workspaces have a known restore procedure and original test suite.
WORKSPACE_TASKS = frozenset({
    "regex-log", "fix-git", "cobol-modernization", "multi-source-data-merger",
    "gcode-to-text", "polyglot-c-py", "cancel-async-tasks", "sqlite-db-truncate",
    "build-pmars", "headless-terminal", "chess-best-move", "circuit-fibsqrt",
    "constraints-scheduling", "adaptive-rejection-sampler", "build-cython-ext",
    "schemelike-metacircular-eval", "winning-avg-corewars", "large-scale-text-editing",
    "write-compressor",
})


def scorer_for(task_id: str) -> str | None:
    if task_id == "log-summary-date-ranges":
        return "tb21_log_summary"
    return "tb21_workspace" if task_id in WORKSPACE_TASKS else None


def fields(spec: dict) -> set[str]:
    return {"task_dir", "image_digest"} if "task_dir" in spec else {"dataset_root"}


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
        if not re.fullmatch("sha256:[0-9a-f]{64}", spec["image_digest"]):
            raise ConfigError("Invalid Docker image digest")
        image = env["docker_image"].rsplit(":", 1)[0] + "@" + spec["image_digest"]
    else:
        image = pinned_image(root, env["docker_image"])
    internet = env.get("allow_internet", True)
    seconds = definition["agent"]["timeout_sec"]
    if type(internet) is not bool or type(seconds) not in (int, float) or not float(seconds).is_integer():
        raise ConfigError(f"Invalid allow_internet or agent.timeout_sec for {task_id}")
    cwd = "/app/personal-site" if task_id == "fix-git" else "/app"
    return TaskSpec(spec["dataset"], task_id, files["instruction.md"].decode(), image, cwd, files,
                    int(seconds),
                    "summary_csv" if task_id == "log-summary-date-ranges" else "app_tar",
                    scorer_for(task_id),
                    allow_internet=internet,
                    metadata={"instruction_source": "task/instruction.md", "allow_internet": internet,
                              "timeout_source": "task.toml:agent.timeout_sec"},
                    resource_overrides={"cpu_millis": 1000 * env["cpus"], "memory_mib": env["memory_mb"]})


def workspace_paths(task_id: str) -> dict[str, str]:
    paths = {"app.tar": "/app"}
    if task_id == "build-pmars":
        paths["local-bin.tar"] = "/usr/local/bin"
    if task_id in {"build-cython-ext", "headless-terminal"}:
        paths["site-packages.tar"] = "/usr/local/lib/python3.13/site-packages"
    return paths


def save_submission(container: str, archive: RunArchive) -> None:
    # Stream untrusted container files as tar. Never extract them on the host.
    task_id = archive._read_json("inputs.json")["task_id"]
    if task_id == "log-summary-date-ranges":
        # Bound missing, symlink and oversized answers without moving the input logs.
        export_file(container, archive.path / "submission/summary.csv", cwd="/app",
                    command=("sh", "-ec", "if [ -f summary.csv ] && [ ! -L summary.csv ]; then head -c 65537 summary.csv; fi"))
        return
    for name, source in workspace_paths(task_id).items():
        export_file(container, archive.path / "submission" / name, source=source)
