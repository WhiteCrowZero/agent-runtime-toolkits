"""Normalize daemon-side resource snapshots without discarding source evidence."""

from collections.abc import Iterator
import json
from pathlib import Path
from typing import Any

from agent_runtime_toolkits.archive.store import RunArchive


def _scalar(files: dict, name: str) -> int | None:
    value = files.get(name, {}).get("text", "")
    return int(value) if value.isdigit() else None


def _counters(files: dict, name: str) -> dict[str, int]:
    counters = {}
    for line in files.get(name, {}).get("text", "").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1].isdigit():
            counters[fields[0]] = int(fields[1])
    return counters


def _instance_metrics(files: dict) -> Iterator[tuple[str, int, str, str]]:
    for source, metric, unit in (
        ("memory.current", "memory_current_bytes", "bytes"),
        ("memory.peak", "memory_peak_bytes", "bytes"),
        ("memory.swap.current", "memory_swap_current_bytes", "bytes"),
        ("pids.current", "cgroup_tasks_current", "tasks"),
        ("pids.peak", "cgroup_tasks_peak", "tasks"),
    ):
        value = _scalar(files, source)
        if value is not None:
            yield metric, value, unit, source
    for source, counters in (
        ("cpu.stat", {
            "usage_usec": ("cpu_usage_usec", "us"), "user_usec": ("cpu_user_usec", "us"),
            "system_usec": ("cpu_system_usec", "us"), "throttled_usec": ("cpu_throttled_usec", "us"),
            "nr_throttled": ("cpu_nr_throttled", "events"),
        }),
        ("memory.events", {"oom": ("memory_oom_events", "events"), "oom_kill": ("memory_oom_kill_events", "events")}),
        ("memory.stat", {"anon": ("memory_anon_bytes", "bytes"), "file": ("memory_file_bytes", "bytes")}),
    ):
        current = _counters(files, source)
        for key, (name, unit) in counters.items():
            if key in current:
                yield name, current[key], unit, source
    for resource in ("cpu", "memory", "io"):
        source = f"{resource}.pressure"
        for line in files.get(source, {}).get("text", "").splitlines():
            fields = line.split()
            for field in fields[1:]:
                if field.startswith("total=") and (total := field.partition("=")[2]).isdigit():
                    yield f"pressure_{resource}_{fields[0]}_total_usec", int(total), "us", source


def normalize_samples(
    archive: RunArchive, raw_name: str, instance_id: str, started_ns: int, finished_ns: int, interval_ms: int,
    *, clock_origin: str = "task_start", root_role: str = "supervisor",
) -> tuple[dict[str, Any], dict[str, Any]]:
    source_path = archive.path / Path(raw_name)
    if not source_path.is_file():
        return {"sample_count": 0, "periodic_sampling": False}, {}
    count = 0
    malformed = 0
    memory_peak = 0
    process_peak = 0
    thread_peak = 0
    deltas = {
        "cpu_usage_usec": "instance_cpu_sample_delta_usec",
        "cpu_throttled_usec": "instance_cpu_throttled_delta_usec",
        "cpu_nr_throttled": "instance_cpu_throttled_events_delta",
        "pressure_cpu_some_total_usec": "instance_cpu_pressure_some_delta_usec",
    }
    counter_samples = {metric: [] for metric in deltas}
    with source_path.open(encoding="utf-8") as source, archive.jsonl(
        f"instances/{instance_id}/resource-samples.jsonl",
    ) as append:
        for line_index, line in enumerate(source, start=1):
            try:
                sample = json.loads(line)
                mono = sample["t_mono_ns"]
                files = sample["files"]
            except (ValueError, TypeError, KeyError):
                malformed += 1
                continue
            if type(mono) is not int or not isinstance(files, dict):
                malformed += 1
                continue
            if not started_ns <= mono <= finished_ns:
                continue
            count += 1
            base = {
                "schema_version": 1, "run_id": archive.run_id, "instance_id": instance_id,
                "t_mono_ns": mono - started_ns, "clock_origin": clock_origin,
                "source_t_mono_ns": mono,
                "availability": "ok", "source_ref": {"path": raw_name, "line": line_index},
            }
            for metric, value, unit, origin in _instance_metrics(files):
                append({
                    **base, "scope": "instance", "scope_id": instance_id, "metric": metric,
                    "value": value, "unit": unit, "source": origin,
                })
                if metric == "memory_current_bytes":
                    memory_peak = max(memory_peak, value)
                elif metric in counter_samples:
                    counter_samples[metric].append(value)
            processes = sample.get("processes", [])
            process_peak = max(process_peak, len(processes))
            thread_peak = max(thread_peak, sum(process["thread_count"] for process in processes))
            for process in processes:
                scope_id = f"{process['pid']}:{process['start_ticks']}"
                for metric, key, unit in (
                    ("process_rss_bytes", "rss_bytes", "bytes"),
                    ("process_cpu_usec", "cpu_usec", "us"),
                    ("process_threads", "thread_count", "threads"),
                ):
                    append({
                        **base, "scope": "process", "scope_id": scope_id,
                        "metric": metric, "value": process[key], "unit": unit,
                        "source": "proc_pid_stat",
                        "role": root_role if process["pid"] == sample["pid"] else "workload_member",
                    })
            for line in files.get("io.stat", {}).get("text", "").splitlines():
                device, _, fields = line.partition(" ")
                for field in fields.split():
                    key, _, value = field.partition("=")
                    if key in ("rbytes", "wbytes") and value.isdigit():
                        append({
                            **base, "scope": "instance", "scope_id": instance_id,
                            "metric": "io_read_bytes" if key == "rbytes" else "io_write_bytes",
                            "value": int(value), "unit": "bytes", "source": "io.stat", "device": device,
                        })
            for line in files.get("proc_net_dev", {}).get("text", "").splitlines():
                interface, delimiter, raw = line.partition(":")
                counters = raw.split()
                if not delimiter or len(counters) < 9 or not (counters[0].isdigit() and counters[8].isdigit()):
                    continue
                for metric, value in (("net_rx_bytes", counters[0]), ("net_tx_bytes", counters[8])):
                    append({
                        **base, "scope": "instance", "scope_id": instance_id,
                        "metric": metric, "value": int(value), "unit": "bytes",
                        "source": "proc_net_dev", "interface": interface.strip(),
                    })
    expected = max(1, (finished_ns - started_ns) // (interval_ms * 1_000_000))
    coverage = {
        "periodic_sampling": count > 0, "sample_count": count, "expected_sample_count": expected,
        "sample_coverage": min(1.0, count / expected), "malformed_samples": malformed,
        "sample_interval_ms": interval_ms,
    }
    summary = {
        "instance_memory_sample_max_bytes": memory_peak, "process_count_sample_max": process_peak,
        "thread_count_sample_max": thread_peak,
    } if count else {}
    for metric, samples in counter_samples.items():
        if len(samples) > 1 and all(first <= second for first, second in zip(samples, samples[1:])):
            summary[deltas[metric]] = samples[-1] - samples[0]
    return coverage, summary
