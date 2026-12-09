"""Run sealed Harbor recordings alone and concurrently in WSL2 or Linux."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from statistics import median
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


def _read_metrics(archive: RunArchive) -> tuple[dict, list[tuple[int, int]]]:
    result = archive._read_json("result.json")
    summary, timing = result["summary"], result["timing"]
    receipt = archive._read_json("replay/receipt.json")
    usage = archive._read_json("provider-usage.json")
    points, counters = [], {}
    name = "instances/harbor-agent/resource-samples.jsonl"
    if name in archive._read_json("manifest.json")["artifacts"]:
        with archive._file(name).open(encoding="utf-8") as source:
            for line in source:
                row = json.loads(line)
                if row["metric"] == "memory_current_bytes":
                    points.append((row["source_t_mono_ns"], row["value"]))
                if row["metric"] == "cpu_throttled_usec" or (
                    row["metric"] in ("net_rx_bytes", "net_tx_bytes") and row.get("interface") != "lo"
                ):
                    key = (row["metric"], row.get("interface"))
                    counters.setdefault(key, []).append(row["value"])
    deltas = {}
    for (metric, _), values in counters.items():
        if len(values) > 1 and all(left <= right for left, right in zip(values, values[1:])):
            deltas[metric] = deltas.get(metric, 0) + values[-1] - values[0]
    token_attempts = [attempt["total_tokens"] for attempt in usage["attempts"]]
    return {
        "reference": archive.reference,
        "task_passed": result["validation_status"] == "passed",
        "execution_status": result["execution_status"],
        "replay_status": result["replay_status"],
        "upstream_connections": receipt.get("upstream_connections"),
        "network_verified": receipt.get("harness_network_verified") is True,
        "response_bodies_identical": receipt.get("response_bodies_identical") is True,
        "agent_started_utc": timing["agent_started_utc"], "agent_finished_utc": timing["agent_finished_utc"],
        "agent_wall_ns": timing["harbor_agent_execution_wall_ns"],
        "cpu_usec": summary.get("instance_cpu_sample_delta_usec"),
        "throttled_usec": deltas.get("cpu_throttled_usec"),
        "memory_peak_bytes": summary.get("instance_memory_sample_max_bytes"),
        "process_peak": summary.get("process_count_sample_max"), "thread_peak": summary.get("thread_count_sample_max"),
        "rx_bytes": deltas.get("net_rx_bytes"), "tx_bytes": deltas.get("net_tx_bytes"),
        "sample_coverage": result["coverage"].get("sample_coverage"),
        "sample_interval_ms": result["coverage"].get("sample_interval_ms"),
        "provider_tokens": sum(token_attempts) if token_attempts and all(type(n) is int for n in token_attempts) else None,
        "model_service_union_ms": usage["timing"]["model_service_wall_union_ms"],
    }, points


def _memory_overlap(series: list[list[tuple[int, int]]], freshness_ns: int) -> dict:
    """Align recent readings inside the common sampler time range."""
    if not series or any(not values for values in series):
        return {"peak_bytes": None, "aligned_readings": 0}
    common_start = max(values[0][0] for values in series)
    common_end = min(values[-1][0] for values in series)
    timeline = sorted((stamp, member, size) for member, values in enumerate(series) for stamp, size in values)
    last = {}
    peak = None
    readings = 0
    index = 0
    while index < len(timeline):
        stamp = timeline[index][0]
        while index < len(timeline) and timeline[index][0] == stamp:
            _, member, size = timeline[index]
            last[member] = (stamp, size)
            index += 1
        if stamp > common_end:
            break
        if stamp < common_start or len(last) != len(series):
            continue
        if all(stamp - when <= freshness_ns for when, _ in last.values()):
            total = sum(size for _, size in last.values())
            peak = max(peak or 0, total)
            readings += 1
    return {"peak_bytes": peak, "aligned_readings": readings}


def _verified(row: dict) -> bool:
    return (
        row.get("execution_status") == "completed" and row.get("task_passed") is True
        and row.get("replay_status") == "matched" and row.get("upstream_connections") == 0
        and row.get("network_verified") is True and row.get("response_bodies_identical") is True
        and row.get("sample_coverage") is not None
    )


def _render(groups: list[dict], locks: list[dict], batch_id: str) -> str:
    def mid(rows: list[dict], key: str, factor: float = 1) -> str:
        values = [row[key] / factor for row in rows if row.get(key) is not None]
        return f"{median(values):.2f}" if values else "缺失"

    lines = [
        "# Harness 异步并发观测", "", f"运行批次 `{batch_id}`。使用 Linux/WSL2、Docker cgroup v2 和离线固定响应。",
        "", "每轮先逐个运行，再让所有实例在服务就绪后同时起跑。表中给出每种条件内的中位数。", "",
        "| Harness | 条件 | 通过/尝试 | Agent 耗时 s | 容器 CPU s | 限流 ms | 内存峰值 MiB | 进程峰值 | 线程峰值 | RX/TX KiB | 采样覆盖 | 响应用量 token |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for member, lock in enumerate(locks):
        for mode, label in (("solo", "单跑"), ("parallel", "并发")):
            rows = [group["members"][str(member)] for group in groups
                    if group["mode"] == mode and str(member) in group["members"]]
            if not rows:
                continue
            lines.append(f"| {lock['agent']} | {label} | {sum(_verified(row) for row in rows)}/{len(rows)} "
                         f"| {mid(rows, 'agent_wall_ns', 1e9)} | {mid(rows, 'cpu_usec', 1e6)} "
                         f"| {mid(rows, 'throttled_usec', 1000)} | {mid(rows, 'memory_peak_bytes', 2**20)} "
                         f"| {mid(rows, 'process_peak')} | {mid(rows, 'thread_peak')} "
                         f"| {mid(rows, 'rx_bytes', 1024)}/{mid(rows, 'tx_bytes', 1024)} "
                         f"| {mid(rows, 'sample_coverage', 0.01)}% | {mid(rows, 'provider_tokens')} |")
    lines.extend(("", "| 并发轮次 | Agent 窗口实际重叠 s | 对齐后的容器内存合计峰值 MiB | 对齐采样数 |",
                  "| ---: | ---: | ---: | ---: |"))
    for group in groups:
        if group["mode"] == "parallel":
            memory = group["simultaneous_memory"]
            overlap = group.get("agent_overlap_s")
            overlap_text = f"{overlap:.3f}" if overlap is not None else "缺失"
            memory_text = f"{memory['peak_bytes'] / 2**20:.2f}" if memory["peak_bytes"] is not None else "缺失"
            lines.append(f"| {group['round']} | {overlap_text} | {memory_text} | {memory['aligned_readings']} |")
    lines.extend(("", "CPU 和网络是采样窗口内计数增量，进程与线程为采样最大值。并发内存只使用共同采样时间段中的新鲜读数。"
                  "回放侧车与 WSL2 启动进程各有独立证据，表中只计受测容器。小任务结果用于验证监测和比较流程。", ""))
    return "\n".join(lines)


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
        locks.append({"reference": ref, "agent": record._read_json("inputs.json")["agent"],
                      "manifest_sha256": hashlib.sha256(record._file("manifest.json").read_bytes()).hexdigest()})
    experiment = "harbor-concurrency"
    group_id = f"{datetime.now(timezone.utc):%Y%m%dt%H%M%Sz}-{uuid4().hex}"
    directory = root / experiment / "batches" / group_id
    directory.mkdir(parents=True)
    plan = {"schema_version": 1, "experiment": experiment, "inputs": locks, "repetitions": repetitions,
            "order": ["solo", "parallel"], "docker": info}
    _replace_bytes(directory / "plan.json", _encode(plan))

    def run_member(member: int, context: dict, gate: Barrier | None) -> tuple[dict, list[tuple[int, int]]]:
        lock = locks[member]
        try:
            source = RunArchive.open(root, lock["reference"])
            if hashlib.sha256(source._file("manifest.json").read_bytes()).hexdigest() != lock["manifest_sha256"]:
                raise ArchiveError("The recording changed after the plan was written")
            result = run_wiremock_trial(root, recording=source.reference, batch_context=context, start_gate=gate)
            archive = RunArchive.open(root, result["reference"])
            row, points = _read_metrics(archive)
            return row, points
        except (ArchiveError, ConfigError, OSError, BrokenBarrierError) as exc:
            if gate is not None:
                gate.abort()
            return {"recording": lock["reference"], "error": str(exc) or type(exc).__name__}, []

    groups = []
    stopped = False
    with (directory / "attempts.jsonl").open("x", encoding="utf-8") as log:
        for number in range(1, repetitions + 1):
            phases = [("solo", [member]) for member in range(len(locks))] + [("parallel", list(range(len(locks))))]
            for mode, members in phases:
                gate = Barrier(len(members)) if mode == "parallel" else None
                group = {"mode": mode, "round": number, "members": {}}
                started, series = monotonic_ns(), []
                with ThreadPoolExecutor(max_workers=len(members)) as pool:
                    futures = {
                        pool.submit(run_member, member, {"batch_id": group_id, "experiment_id": experiment,
                                    "round": number, "mode": mode, "member": member, "warmup": False}, gate): member
                        for member in members
                    }
                    for future in as_completed(futures):
                        member = str(futures[future])
                        row, points = future.result()
                        group["members"][member] = row
                        series.append(points)
                        log.write(json.dumps({"round": number, "mode": mode, "member": member, **row}) + "\n")
                        log.flush()
                group["elapsed_ns"] = monotonic_ns() - started
                group["simultaneous_memory"] = _memory_overlap(series, freshness_ns=400_000_000)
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
    (directory / "report.md").write_text(_render(groups, locks, group_id), encoding="utf-8")
    return outcome, 0 if passed == expected and outcome["parallel_overlap_verified"] else 1
