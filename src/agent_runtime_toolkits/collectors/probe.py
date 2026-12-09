"""An archived test of Docker's actual cgroup limits."""

from dataclasses import asdict
from pathlib import Path
from typing import Any

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.runtimes.docker import (
    DockerError, container_id, container_state, docker, docker_info, local_image, read_namespace,
)

LIMITS = {
    "cpu.max": "50000 100000",
    "memory.max": "134217728",
    "memory.swap.max": "0",
    "pids.max": "64",
}
CORE_SOURCES = ("cpu.stat", "memory.current", "memory.events", "pids.current")


def run_probe(data_root: Path, image_reference: str) -> dict[str, Any]:
    archive = RunArchive.create(
        data_root, "preflight", [{"instance_id": "limits", "harness": "calibration"}], backend="docker",
    )
    archive.transition("preparing")
    environment = discover()
    archive.write_json("config.resolved.json", {
        "image": image_reference, "limits": LIMITS, "measurement_eligible": False,
    })
    instance = None
    errors = []
    snapshot: dict[str, Any] = {}
    resolved_image = None
    engine = None
    limits: dict[str, bool] = {}
    capabilities: dict[str, str] = {}
    try:
        engine = docker_info()
        archive.bind_daemon(engine["daemon_id"])
        if engine["cgroup_version"] != "2":
            raise DockerError(f"Expected daemon cgroup v2, found {engine['cgroup_version']}")
        image = local_image(image_reference)
        resolved_image = asdict(image)
        instance = container_id(docker(
            "run", "-d", "--pull", "never", "--network", "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--cpu-quota", "50000", "--cpu-period", "100000",
            "--memory", "128m", "--memory-swap", "128m", "--pids-limit", "64",
            "--label", f"agent-runtime-toolkits.run={archive.run_id}",
            image.id, "python", "-c", "import time; time.sleep(55)",
        ))
        pid = container_state(instance).get("Pid")
        if type(pid) is not int or pid <= 0:
            raise DockerError("The probe container has no live daemon PID")
        archive.transition("running")
        snapshot = read_namespace(image, instance, pid)
        files = snapshot["files"]
        limits = {name: files.get(name, {}).get("text") == expected for name, expected in LIMITS.items()}
        capabilities = {name: entry["availability"] for name, entry in files.items()}
        missing = [name for name in CORE_SOURCES if capabilities.get(name) != "ok"]
        if missing or not all(limits.values()):
            errors.append(f"Limits verified: {limits}. Missing core sources: {missing}")
    except DockerError as exc:
        errors.append(str(exc))
    finally:
        if instance is not None:
            try:
                docker("container", "rm", "-f", instance)
            except DockerError as exc:
                errors.append(str(exc))

    archive.transition("finalizing")
    archive.write_json("environment.json", {**environment, "docker": engine})
    archive.write_json("inputs.json", {"task_id": "docker-limits-probe", "resolved_image": resolved_image})
    archive.write_json("instances/limits/cgroup-snapshot.json", snapshot)
    coverage = {"cgroup_sources": capabilities, "limits": limits}
    result = {
        "execution_status": "completed" if snapshot else ("launch_error" if instance else "not_started"),
        "validation_status": "failed" if errors else "passed",
        "collection_status": "complete" if capabilities and all(x == "ok" for x in capabilities.values())
        else ("partial" if capabilities else "not_started"),
        "replay_status": "not_applicable",
        "launched": instance is not None,
        "exit_code": None,
        "signal": None,
        "flags": {"measurement_eligible": False, "environment_probe": True},
        "timing": {},
        "coverage": coverage,
        "summary": {"passed": not errors},
        "errors": errors,
    }
    archive.write_json("result.json", result)
    archive.seal((
        "config.resolved.json", "environment.json", "inputs.json", "result.json",
        "instances/limits/cgroup-snapshot.json",
    ), coverage)
    return {
        "reference": archive.reference, "archive": str(archive.path),
        "docker": engine, "resolved_image": resolved_image, "result": result,
    }
