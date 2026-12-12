"""Run sealed Harbor recordings alone and concurrently in WSL2 or Linux."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from threading import Barrier, BrokenBarrierError
from time import monotonic_ns
from uuid import uuid4

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive, _replace_bytes
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.replay.wiremock import run_wiremock_trial
from agent_runtime_toolkits.runtimes.docker import DockerError, docker_info


def _encode(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _read_attempt(archive: RunArchive) -> dict:
    result = archive._read_json("result.json")
    timing = result["timing"]
    receipt = archive._read_json("replay/receipt.json")
    return {
        "reference": archive.reference,
        "task_passed": result["validation_status"] == "passed",
        "execution_status": result["execution_status"],
        "replay_status": result["replay_status"],
        "upstream_connections": receipt.get("upstream_connections"),
        "network_verified": receipt.get("harness_network_verified") is True,
        "response_bodies_identical": receipt.get("response_bodies_identical") is True,
        "agent_started_utc": timing["agent_started_utc"], "agent_finished_utc": timing["agent_finished_utc"],
        "agent_wall_ns": timing.get("harbor_agent_execution_wall_ns"),
    }


def _verified(row: dict) -> bool:
    return (
        row.get("execution_status") == "completed" and row.get("task_passed") is True
        and row.get("replay_status") == "matched" and row.get("upstream_connections") == 0
        and row.get("network_verified") is True and row.get("response_bodies_identical") is True
    )


def run_concurrency(root: Path, references: list[str], repetitions: int) -> tuple[dict, int]:
    if sys.platform != "linux":
        raise ConfigError("Run the concurrency experiment in Linux or WSL2")
    if len(references) < 2 or not 1 <= repetitions <= 20 or len(references) > 8:
        raise ConfigError("Provide 2 to 8 recordings and 1 to 20 repetitions")
    try:
        info = docker_info()
    except DockerError as exc:
        raise ConfigError(str(exc)) from exc
    if info["cgroup_version"] != "2":
        raise ConfigError("Concurrent monitoring requires Docker cgroup v2")
    root = root.resolve()
    locks = []
    for ref in references:
        record = RunArchive.open(root, ref)
        record.verify()
        receipt, result = (record._read_json(file) for file in ("replay/receipt.json", "result.json"))
        if receipt.get("engine") != "WireMock" or receipt.get("status") != "recorded" or result["validation_status"] != "passed":
            raise ConfigError(f"Expected a passing WireMock recording: {ref}")
        locks.append({"reference": ref, "agent": record._read_json("inputs.json")["agent"]})
    experiment = "harbor-concurrency"
    group_id = f"{datetime.now(timezone.utc):%Y%m%dt%H%M%Sz}-{uuid4().hex}"
    directory = root / experiment / "batches" / group_id
    directory.mkdir(parents=True)
    plan = {"schema_version": 1, "experiment": experiment, "inputs": locks, "repetitions": repetitions,
            "order": ["solo", "parallel"], "docker": info}
    _replace_bytes(directory / "plan.json", _encode(plan))

    def run_member(member: int, context: dict, gate: Barrier | None) -> dict:
        lock = locks[member]
        try:
            source = RunArchive.open(root, lock["reference"])
            result = run_wiremock_trial(root, recording=source.reference, batch_context=context, start_gate=gate)
            archive = RunArchive.open(root, result["reference"])
            return _read_attempt(archive)
        except (ArchiveError, ConfigError, OSError, BrokenBarrierError) as exc:
            if gate is not None:
                gate.abort()
            return {"recording": lock["reference"], "error": str(exc) or type(exc).__name__}

    groups = []
    stopped = False
    with (directory / "attempts.jsonl").open("x", encoding="utf-8") as log:
        for number in range(1, repetitions + 1):
            phases = [("solo", [member]) for member in range(len(locks))] + [("parallel", list(range(len(locks))))]
            for mode, members in phases:
                gate = Barrier(len(members)) if mode == "parallel" else None
                group = {"mode": mode, "round": number, "members": {}}
                started = monotonic_ns()
                with ThreadPoolExecutor(max_workers=len(members)) as pool:
                    futures = {
                        pool.submit(run_member, member, {"batch_id": group_id, "experiment_id": experiment,
                                    "round": number, "mode": mode, "member": member, "warmup": False}, gate): member
                        for member in members
                    }
                    for future in as_completed(futures):
                        member = str(futures[future])
                        row = future.result()
                        group["members"][member] = row
                        log.write(json.dumps({"round": number, "mode": mode, "member": member, **row}) + "\n")
                        log.flush()
                group["elapsed_ns"] = monotonic_ns() - started
                rows = list(group["members"].values())
                if all(row.get("agent_started_utc") and row.get("agent_finished_utc") for row in rows):
                    start = max(datetime.fromisoformat(row["agent_started_utc"]) for row in rows)
                    end = min(datetime.fromisoformat(row["agent_finished_utc"]) for row in rows)
                    group["agent_overlap_s"] = max(0, (end - start).total_seconds())
                groups.append(group)
                if any("error" in row for row in rows):
                    stopped = True
                    break
            if stopped:
                break
    passed = sum(_verified(row) for group in groups for row in group["members"].values())
    overlaps = [group.get("agent_overlap_s", 0) for group in groups if group["mode"] == "parallel"]
    attempts = sum(len(group["members"]) for group in groups)
    expected = 2 * len(locks) * repetitions
    outcome = {"batch_id": group_id, "directory": str(directory), "attempts": attempts, "passed": passed,
               "not_launched": expected - attempts,
               "parallel_overlap_verified": len(overlaps) == repetitions and all(value > 0 for value in overlaps)}
    _replace_bytes(directory / "result.json", _encode({**outcome, "groups": groups}))
    return outcome, 0 if passed == expected and outcome["parallel_overlap_verified"] else 1
