"""Run a local Terminal-Bench 2.1 task and retain the final workspace."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import tomllib

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.runtimes.docker import DockerError, container_id
from . import Task, pinned_image


def load_task(config: HarnessConfig, base: Path, spec: dict) -> Task:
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
    config = replace(config, environment_image=image,
                     resources=replace(config.resources, cpu_millis=1000 * env["cpus"], memory_mib=env["memory_mb"]),
                     task_timeout_s=min(config.task_timeout_s, int(definition["agent"]["timeout_sec"])))
    cwd = "/app/personal-site" if task_id == "fix-git" else "/app"
    inputs = {"dataset": spec["dataset"], "task_id": task_id}
    return Task(config, files["instruction.md"].decode(), inputs, container_cwd=cwd, files=files,
                save_submission=save_submission)


def save_submission(container: str, archive: RunArchive) -> None:
    # Stream untrusted container files as tar. Never extract them on the host.
    paths = {"app.tar": "/app"}
    if archive._read_json("inputs.json")["task_id"] == "build-pmars":
        paths["local-bin.tar"] = "/usr/local/bin"
    directory = archive.path / "submission"
    directory.mkdir()
    for name, source in paths.items():
        temp = directory / (name + ".partial")
        with temp.open("xb") as stream:
            result = subprocess.run(["docker", "cp", f"{container_id(container)}:{source}", "-"],
                                    stdout=stream, stderr=subprocess.PIPE, timeout=120)
        if result.returncode:
            raise DockerError(result.stderr.decode(errors="replace"))
        temp.rename(directory / name)
