"""The single qualified, CSV-only Terminal-Bench 2.1 task."""

from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
from threading import Timer
import tomllib

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError, validate_id
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.runtimes.docker import DockerError, container_id, docker
from . import Task


def load_log_summary(config: HarnessConfig, base: Path, spec: dict) -> Task:
    fields = {"schema_version", "experiment_id", "dataset", "task_id", "task_dir", "image_digest",
              "verifier_image", "task_timeout_s", "model_step_limit", "sha256"}
    if set(spec) != fields or spec["schema_version"] != 1:
        raise ConfigError(f"Invalid task config version or fields: {sorted(fields ^ spec.keys())}")
    root = (base / spec["task_dir"]).resolve()
    files = {name: (root / name).read_bytes() for name in ("task.toml", "instruction.md", "tests/test_outputs.py")}
    if {name: sha256(data).hexdigest() for name, data in files.items()} != spec["sha256"]:
        raise ConfigError("TB2.1 task files differ from the pinned SHA-256 values")
    definition = tomllib.loads(files["task.toml"].decode())
    instruction = files["instruction.md"].decode()
    env = definition["environment"]
    if (definition["task"]["name"] != f"terminal-bench/{spec['task_id']}" or not instruction.strip()
            or env["docker_image"] != "alexgshaw/log-summary-date-ranges:20251031"
            or not re.fullmatch("sha256:[0-9a-f]{64}", spec["image_digest"])):
        raise ConfigError("Unexpected TB2.1 log-summary task or image")
    for key in ("task_timeout_s", "model_step_limit"):
        if type(spec[key]) is not int or spec[key] <= 0:
            raise ConfigError(f"{key} must be a positive integer")
    if spec["task_timeout_s"] > definition["agent"]["timeout_sec"]:
        raise ConfigError("Task timeout exceeds the benchmark agent budget")
    if not isinstance(spec["verifier_image"], str) or not spec["verifier_image"].strip():
        raise ConfigError("A local verifier_image is required")
    config = replace(config, experiment_id=validate_id(spec["experiment_id"], "experiment_id"),
                     environment_image=env["docker_image"].split(":")[0] + "@" + spec["image_digest"],
                     resources=replace(config.resources, cpu_millis=1000 * env["cpus"], memory_mib=env["memory_mb"]),
                     task_timeout_s=spec["task_timeout_s"], model_step_limit=spec["model_step_limit"])
    inputs = {"dataset": spec["dataset"], "task_id": spec["task_id"], "sha256": spec["sha256"],
              "evaluator": "pytest", "output": "/app/summary.csv"}
    return Task(config, instruction, LogSummary(int(definition["verifier"]["timeout_sec"])), inputs,
                container_cwd="/app", verifier_image=spec["verifier_image"], files=files)


def _submission(container: str) -> bytes | None:
    # Read a bounded tar stream. Never extract container paths or links on the host.
    command = ["docker", "cp", f"{container_id(container)}:/app/summary.csv", "-"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        timer = Timer(20, proc.kill)
        timer.start()
        try:
            payload = proc.stdout.read(128 * 1024)
            if len(payload) == 128 * 1024:
                proc.kill()
                return None
            if proc.wait():
                error = proc.stderr.read().decode(errors="replace")
                if "Could not find the file" in error:
                    return None
                raise DockerError(error or "Timed out copying the submission")
        finally:
            timer.cancel()
    with tarfile.open(fileobj=BytesIO(payload), mode="r:") as stream:
        entry = stream.next()
        if not entry or entry.name != "summary.csv" or not entry.isfile() or entry.size > 65536:
            return None
        return stream.extractfile(entry).read()


@dataclass(frozen=True)
class LogSummary:
    timeout: int

    def evaluate(self, workspace: Path, container: str | None, archive: RunArchive, *,
                 verifier_id: str | None = None) -> str:
        if not container or not verifier_id:
            raise DockerError("Missing task container or verifier image")
        csv = _submission(container)
        if csv is None:
            archive.write_bytes("validation/pytest.log", b"Missing or invalid /app/summary.csv\n")
            return "failed"
        archive.write_bytes("validation/summary.csv", csv)
        directory = archive.path / "validation"
        logs = directory / "logs"
        logs.mkdir()
        name = f"art-verifier-{archive.run_id}"
        command = [
            "docker", "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
            "--label", f"agent-runtime-toolkits.run={archive.run_id}", "--label", "agent-runtime-toolkits.role=verifier",
            "--read-only", "--tmpfs", "/tmp", "--user", f"{os.getuid()}:{os.getgid()}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "256m", "--pids-limit", "32",
            "--mount", f"type=bind,source={directory / 'summary.csv'},target=/app/summary.csv,readonly",
            "--mount", f"type=bind,source={archive.path / 'task/tests'},target=/tests,readonly",
            "--mount", f"type=bind,source={logs},target=/logs/verifier",
            verifier_id, "python", "-B", "-m", "pytest", "-p", "no:cacheprovider",
            "--ctrf", "/logs/verifier/ctrf.json", "/tests/test_outputs.py", "-rA",
        ]
        try:
            run = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            archive.write_bytes("validation/pytest.log", exc.stdout or b"")
            docker("container", "rm", "-f", name)
            raise DockerError("TB2.1 verifier timed out") from exc
        archive.write_bytes("validation/pytest.log", run.stdout)
        if run.returncode not in (0, 1):
            raise DockerError(f"Verifier exited with {run.returncode}, see validation/pytest.log")
        summary = json.loads((logs / "ctrf.json").read_bytes())["results"]["summary"]
        if summary["tests"] != 2 or summary["passed"] + summary["failed"] != 2 or bool(summary["failed"]) != bool(run.returncode):
            raise DockerError("Incomplete or inconsistent TB2.1 test report")
        return "failed" if run.returncode else "passed"
