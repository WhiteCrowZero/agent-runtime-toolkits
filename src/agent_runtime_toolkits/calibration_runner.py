"""Execute a configured calibration workload in its own Docker cgroup."""

import json
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.config import ConfigError, ExperimentConfig
from agent_runtime_toolkits.runtimes.docker import (
    DockerError,
    container_id,
    container_state,
    docker,
    docker_info,
    local_image,
    read_namespace,
    start_sampler,
)
from agent_runtime_toolkits.runtimes.supervisor import SUPERVISOR

CASES = {
    "cpu-fixed": "cpu",
    "idle": "idle",
    "memory-hold": "memory",
    "concurrent-tasks": "concurrency",
    "short-children": "short-children",
    "io-fixed": "io",
    "exit-error": "exit-error",
    "sampling-window": "sampling-window",
}


def _wait_file(path: Path, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Container did not publish {path.name} within {seconds}s")
        time.sleep(0.05)

def _wait_receipt(path: Path, seconds: int) -> dict[str, Any]:
    _wait_file(path, seconds)
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Invalid container receipt: {path.name}")
    return value


def _stat_value(snapshot: dict[str, Any], file: str, field: str) -> int | None:
    body = snapshot.get("files", {}).get(file, {}).get("text", "")
    for line in body.splitlines():
        words = line.split()
        if len(words) == 2 and words[0] == field and words[1].isdigit():
            return int(words[1])
    return None


def run_calibration(
    config: ExperimentConfig, data_root: Path, benchmark_root: Path, image_reference: str,
    *, batch_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    case = CASES.get(config.task_id)
    if case is None:
        raise ConfigError(f"No local calibration task named {config.task_id!r}")
    source = (benchmark_root / "calibration").resolve()
    try:
        scripts = {name: (source / name).read_bytes() for name in ("workload.py", "verify.py")}
    except OSError as exc:
        raise ConfigError(f"Calibration scripts are missing in {source}: {exc}") from exc

    instance_id = config.instances[0].id
    archive = RunArchive.create(
        data_root, config.experiment_id,
        [{"instance_id": instance_id, "harness": "calibration"}], backend="docker",
    )
    archive.transition("preparing")
    folder = f"instances/{instance_id}/control"
    control = archive.path / folder
    control.mkdir(parents=True)
    fixture = archive.path / f"instances/{instance_id}/inputs"
    for name, contents in scripts.items():
        archive.write_bytes(f"instances/{instance_id}/inputs/{name}", contents)
    archive.write_json("config.resolved.json", {
        **config.to_dict(), "image_reference": image_reference,
        **({"batch": batch_context} if batch_context is not None else {}),
    })
    instance = None
    sampler = None
    sampler_receipt: dict[str, Any] = {}
    engine = None
    resolved_image = None
    receipt: dict[str, Any] = {}
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    execution = "launch_error"
    validation = "not_run"
    errors: list[str] = []
    launched = False
    try:
        engine = docker_info()
        archive.bind_daemon(engine["daemon_id"])
        if engine["cgroup_version"] != "2":
            raise DockerError("Calibration requires a cgroup v2 daemon")
        image = local_image(image_reference)
        resolved_image = asdict(image)
        memory = config.resources.memory_mib * 1024 * 1024
        memory_and_swap = memory + config.resources.swap_mib * 1024 * 1024
        quota = config.resources.cpu_millis * 100
        owner = control.stat()
        instance = container_id(docker(
            "run", "-d", "--pull", "never", "--network", "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", f"{owner.st_uid}:{owner.st_gid}",
            "--label", f"agent-runtime-toolkits.run={archive.run_id}",
            "--cpu-period", "100000", "--cpu-quota", str(quota),
            "--memory", str(memory), "--memory-swap", str(memory_and_swap),
            "--pids-limit", str(config.resources.pids_max),
            "--mount", f"type=bind,source={fixture},target=/fixture,readonly",
            "--mount", f"type=bind,source={control},target=/control",
            image.id, "python", "-u", "-c", SUPERVISOR, str(config.timeout_s), case,
        ))
        _wait_receipt(control / "ready.json", 15)
        pid = container_state(instance).get("Pid")
        if type(pid) is not int or pid <= 0:
            raise DockerError("Container has no live daemon PID")
        before = read_namespace(image, instance, pid)
        expected = {
            "cpu.max": f"{quota} 100000", "memory.max": str(memory),
            "memory.swap.max": str(memory_and_swap - memory), "pids.max": str(config.resources.pids_max),
        }
        for name, value in expected.items():
            if before["files"].get(name, {}).get("text") != value:
                raise DockerError(f"Effective cgroup limit differs for {name}")
        if config.collection.profile != "minimal":
            sampler = start_sampler(
                image, instance, pid, str(control), config.collection.interval_ms,
                config.timeout_s + 35, archive.run_id,
            )
            _wait_file(control / "sampler-ready", 10)
        archive.transition("running")
        archive.write_bytes(f"{folder}/start", b"")
        _wait_receipt(control / "started.json", 10)
        launched = True
        received = _wait_receipt(control / "receipt.json", config.timeout_s + 5)
        result_code = received.get("exit_code")
        if any(type(received.get(key)) is not int for key in ("exit_code", "started_ns", "finished_ns")):
            raise ValueError("Invalid workload receipt")
        receipt = received
        execution = "timeout" if receipt.get("termination") == "timeout" else (
            "completed" if result_code == 0 else "exited_error"
        )
        try:
            after = read_namespace(image, instance, pid)
        except DockerError as exc:
            errors.append(f"Final cgroup sample: {exc}")
        oom_before = _stat_value(before, "memory.events", "oom_kill")
        oom_after = _stat_value(after, "memory.events", "oom_kill")
        if execution == "exited_error" and oom_before is not None and oom_after is not None and oom_after > oom_before:
            execution = "oom_killed"
        if sampler is not None:
            archive.write_bytes(f"{folder}/stop-sampling", b"")
            try:
                sampler_receipt = _wait_receipt(control / "sampler-receipt.json", 5)
            except (ValueError, OSError) as exc:
                errors.append(f"Collector did not finish: {exc}")
        archive.write_bytes(f"{folder}/release", b"")
    except (DockerError, OSError, ValueError, KeyError) as exc:
        errors.append(str(exc))
        if isinstance(exc, TimeoutError) and launched:
            execution = "timeout"
        if instance is not None and execution in ("launch_error", "timeout"):
            try:
                if container_state(instance).get("OOMKilled") and execution != "timeout":
                    execution = "oom_killed"
            except DockerError as state_error:
                errors.append(f"Container state not available: {state_error}")
    except KeyboardInterrupt:
        execution = "cancelled"
        errors.append("Interrupted by caller")
    finally:
        for owned in (sampler, instance):
            if owned is not None:
                try:
                    docker("container", "rm", "-f", owned)
                except DockerError as exc:
                    errors.append(str(exc))

    launched = launched or (control / "started.json").is_file()
    archive.transition("finalizing")
    if execution == "completed":
        try:
            checked = subprocess.run(
                (sys.executable, str(fixture / "verify.py"), case, str(control / "stdout.log")),
                capture_output=True, timeout=30, check=False,
            )
            archive.write_bytes("validation/stdout.log", checked.stdout)
            archive.write_bytes("validation/stderr.log", checked.stderr)
            validation = "passed" if checked.returncode == 0 else "failed"
        except (OSError, subprocess.TimeoutExpired) as exc:
            validation = "error"
            errors.append(str(exc))

    environment = discover()
    archive.write_json("environment.json", {**environment, "docker": engine})
    archive.write_json("inputs.json", {
        "task_id": config.task_id, "case": case, "resolved_image": resolved_image,
        "sources": sorted(scripts),
    })
    archive.write_json(f"instances/{instance_id}/cgroup-start.json", before)
    archive.write_json(f"instances/{instance_id}/cgroup-end.json", after)
    coverage: dict[str, Any] = {
        "cgroup_start": bool(before), "cgroup_end": bool(after),
        "cgroup_sources": {name: row["availability"] for name, row in before.get("files", {}).items()},
    }
    from agent_runtime_toolkits.collectors.session import summarize
    quality = []
    if sampler and receipt:
        coverage["periodic"] = summarize(control / "samples.raw.jsonl", quality, "container",
                                          config.collection.interval_ms, receipt["started_ns"],
                                          receipt["finished_ns"])
        if (sampler_receipt.get("samples") != coverage["periodic"]["samples"]
                or sampler_receipt.get("stop_reason") != "stop_requested"):
            quality.append("invalid_sampler_receipt")
    coverage["issues"] = sorted(set(quality))
    complete = bool(before and after and receipt and not quality and not errors
                    and (sampler_receipt or config.collection.profile == "minimal"))
    summary = {}
    if sampler_receipt:
        summary["collector_cpu_ns"] = sampler_receipt["collector_cpu_ns"]
        summary["collector_peak_rss_bytes"] = sampler_receipt["collector_peak_rss_bytes"]
    result = {
        "execution_status": execution, "validation_status": validation,
        "collection_status": "complete" if complete else "partial" if before or after else "not_started",
        "replay_status": "not_applicable",
        "launched": launched, "exit_code": receipt.get("exit_code"),
        "signal": -receipt["exit_code"] if receipt.get("exit_code", 0) < 0 else None,
        "flags": {
            "measurement_eligible": False, "calibration": True,
            **({"warmup": batch_context["warmup"]} if batch_context is not None else {}),
        },
        "summary": summary,
        "timing": {"task_wall_ns": receipt["finished_ns"] - receipt["started_ns"]} if receipt else {},
        "coverage": coverage, "errors": errors,
    }
    archive.write_json("result.json", result)
    artifacts = tuple(
        path.relative_to(archive.path).as_posix()
        for path in archive.path.rglob("*")
        if path.is_file() and path != archive.path / "manifest.json"
    )
    archive.seal(artifacts, coverage)
    return {"reference": archive.reference, "archive": str(archive.path), "result": result}
