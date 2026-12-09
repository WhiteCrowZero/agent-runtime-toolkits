"""Initial lifecycle for a local smoke run."""

from pathlib import Path
from subprocess import TimeoutExpired
import time
from typing import Any

from agent_runtime_toolkits.adapters.calibration import EXPECTED_OUTPUT, smoke_command
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.runtimes.host import run_smoke_process


def run_smoke(data_root: Path) -> dict[str, Any]:
    """Exercise subprocess, verification and archival without measuring a harness."""
    archive = RunArchive.create(
        data_root, "scaffold", [{"instance_id": "smoke", "harness": "calibration"}],
    )
    archive.transition("preparing")
    timeout_s = 10
    archive.write_json("config.resolved.json", {
        "schema_version": 1,
        "mode": "local",
        "task_id": "scaffold-smoke",
        "timeout_s": timeout_s,
        "measurement_eligible": False,
    })
    archive.write_json("environment.json", discover())
    archive.write_json("inputs.json", {
        "task_id": "scaffold-smoke",
        "entrypoint": "agent_runtime_toolkits.adapters.calibration",
        "expected_stdout": EXPECTED_OUTPUT.decode("ascii"),
    })
    stdout = stderr = b""
    archive.transition("running")
    started_ns = time.monotonic_ns()
    exit_code = None
    launched = False
    errors = []
    try:
        process = run_smoke_process(smoke_command(), archive.path, timeout_s)
        launched = True
        exit_code, stdout, stderr = process.returncode, process.stdout, process.stderr
        execution_status = "completed" if exit_code == 0 else "exited_error"
    except TimeoutExpired as exc:
        launched = True
        execution_status = "timeout"
        stdout, stderr = exc.stdout or b"", exc.stderr or b""
        errors.append(str(exc))
    except OSError as exc:
        execution_status = "launch_error"
        errors.append(str(exc))
    elapsed_ns = time.monotonic_ns() - started_ns
    archive.transition("finalizing")

    validation_status = "not_run"
    if execution_status == "completed":
        validation_status = "passed" if stdout.strip() == EXPECTED_OUTPUT else "failed"
    log_prefix = "instances/smoke"
    stdout_file = f"{log_prefix}/stdout.log"
    stderr_file = f"{log_prefix}/stderr.log"
    archive.write_bytes(stdout_file, stdout)
    archive.write_bytes(stderr_file, stderr)

    coverage = {"runtime_metrics": "not_collected", "native_trace": "not_collected"}
    result = {
        "schema_version": 1,
        "execution_status": execution_status,
        "validation_status": validation_status,
        "collection_status": "not_started",
        "replay_status": "not_applicable",
        "launched": launched,
        "exit_code": exit_code,
        "signal": -exit_code if exit_code is not None and exit_code < 0 else None,
        "flags": {"scaffold_smoke": True, "measurement_eligible": False},
        "timing": {"smoke_elapsed_ns": elapsed_ns},
        "coverage": coverage,
        "summary": {},
        "errors": errors,
    }
    archive.write_json("result.json", result)
    archive.seal(
        ("config.resolved.json", "environment.json", "inputs.json", stdout_file, stderr_file, "result.json"),
        coverage,
    )
    return {"reference": archive.reference, "archive": str(archive.path), "result": result}
