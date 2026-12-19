"""Sample a launched process and its descendants outside the measured tree."""

from collections import Counter
from contextlib import nullcontext
import json
import os
from pathlib import Path
from threading import Event
import time

import psutil

from agent_runtime_toolkits.collectors.discovery import TreeDiscovery


_STATUS_COUNTERS = {
    "Threads": "thread_count",
    "voluntary_ctxt_switches": "voluntary_switches",
    "nonvoluntary_ctxt_switches": "involuntary_switches",
}


def _memory_fields(path: Path, names: set[str]) -> dict[str, int]:
    fields = {}
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            key, _, value = line.partition(":")
            if key in _STATUS_COUNTERS and value.strip().isdigit():
                fields[key] = int(value)
            elif key in names:
                amount, unit = value.split()
                if unit == "kB":
                    fields[key] = int(amount) * 1024
    return fields


def process_memory(pid: int, proc: Path = Path("/proc"), *, counters=False) -> dict:
    """Read Linux resident breakdown and proportional/private memory independently."""
    folder = proc / str(pid)
    values = {}
    availability = {}
    for filename, names in (
        ("status", {"RssAnon", "RssFile", "RssShmem", "VmSwap"}),
        ("smaps_rollup", {"Pss", "Private_Clean", "Private_Dirty", "Private_Hugetlb", "Swap"}),
    ):
        try:
            fields = _memory_fields(folder / filename, names)
            values.update(fields)
            availability[filename] = "ok" if names - {"Private_Hugetlb"} <= fields.keys() else "partial"
        except PermissionError:
            availability[filename] = "permission_denied"
        except FileNotFoundError:
            availability[filename] = "unsupported" if folder.is_dir() else "missing"
        except (ValueError, OSError):
            availability[filename] = "missing"
    private = None
    if {"Private_Clean", "Private_Dirty"} <= values.keys():
        private = values["Private_Clean"] + values["Private_Dirty"] + values.get("Private_Hugetlb", 0)
    extra = {key: values[k] for k, key in _STATUS_COUNTERS.items() if counters and k in values}
    return {
        **extra,
        "pss_bytes": values.get("Pss"), "uss_bytes": private,
        "rss_anon_bytes": values.get("RssAnon"), "rss_file_bytes": values.get("RssFile"),
        "rss_shmem_bytes": values.get("RssShmem"), "swap_bytes": values.get("Swap", values.get("VmSwap")),
        "swap_source": "smaps_rollup" if "Swap" in values else "status" if "VmSwap" in values else None,
        "memory_availability": availability,
    }


def identity(pid, proc=Path("/proc"), *, diagnostic=False):
    info = {"role": "Harness", "role_basis": "launched_process_tree"}
    for name, read in (
        ("pid_namespace", lambda: os.readlink(proc / str(pid) / "ns/pid")),
        ("cgroup", lambda: next(line[3:] for line in (proc / str(pid) / "cgroup").read_text(encoding="utf-8").splitlines()
                                if line.startswith("0::"))),
    ):
        try:
            info[name] = read()
        except (OSError, StopIteration) as exc:
            info[name] = None
            info[name + "_reason"] = type(exc).__name__
    try:
        stat = (proc / str(pid) / "stat").read_bytes().rpartition(b") ")[2].split(None, 10)
        info.update(minor_faults=int(stat[7]), major_faults=int(stat[9]))
    except (OSError, ValueError, IndexError) as exc:
        for key in ("minor_faults", "major_faults"):
            info[key] = None
            info[key + "_reason"] = type(exc).__name__
    if diagnostic:
        try:
            info["io"] = {k: int(v) for k, v in (line.split(":") for line in
                          (proc / str(pid) / "io").read_text(encoding="ascii").splitlines())}
        except (OSError, ValueError) as exc:
            info.update(io=None, io_reason=type(exc).__name__)
    return info


def _complete_counters(process, record):
    """Use psutil for fields unavailable in the current status read."""
    if "thread_count" not in record:
        record["thread_count"] = process.num_threads()
    keys = ("voluntary_switches", "involuntary_switches")
    if all(key in record for key in keys):
        return
    try:
        cs = process.num_ctx_switches()
        record.update(voluntary_switches=cs.voluntary, involuntary_switches=cs.involuntary)
    except (psutil.Error, OSError, NotImplementedError) as exc:
        for key in keys:
            if key not in record:
                record[key] = None
                record[key + "_reason"] = type(exc).__name__


def sample_process_tree(pid: int, path: Path, stop: Event, interval_ms: int, *,
                        instance_id: str | None = None, diagnostic=False, audit_stats=None, group=None) -> None:
    try:
        root = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    context = TreeDiscovery(root, audit_stats, group) if instance_id is not None else nullcontext()
    period_ns = interval_ms * 1_000_000
    deadline = time.monotonic_ns()
    with context as discovery, path.open("x", encoding="utf-8") as stream:
        while not stop.is_set() and root.is_running():
            start = time.monotonic_ns()
            utc = time.time_ns()
            records = []
            reasons = Counter()
            metadata = {}
            try:
                if discovery:
                    children, metadata["discovery"] = discovery.children(start)
                else:
                    children = root.children(recursive=True)
            except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
                children = []
                if discovery:
                    metadata["discovery"] = {"method": "failed", "fallback": type(exc).__name__}
                reasons[type(exc).__name__] += 1
            for process in (root, *children):
                try:
                    with process.oneshot():
                        cpu = process.cpu_times()
                        record = {
                            "pid": process.pid, "parent_pid": process.ppid(), "name": process.name(),
                            "create_time_s": process.create_time(), "cpu_usec": round((cpu.user + cpu.system) * 1_000_000),
                            "rss_bytes": process.memory_info().rss,
                        }
                        if instance_id is None:
                            record["thread_count"] = process.num_threads()
                        else:
                            record.update(process_memory(process.pid, counters=True))
                            _complete_counters(process, record)
                    if instance_id is not None:
                        record.update(user_cpu_us=round(cpu.user*1e6), system_cpu_us=round(cpu.system*1e6))
                        record.update(identity(process.pid, diagnostic=diagnostic))
                        if instance_id == "tool-worker":
                            record.update(role="Replay", role_basis="tool_worker_process_tree")
                        if not process.is_running():
                            reasons["exited_or_reused"] += 1
                            continue
                    records.append(record)
                except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
                    reasons[type(exc).__name__] += 1
            stream.write(json.dumps({
                **metadata, "source": "psutil", "scope": "harness_host_process_tree" if instance_id else "harbor_host_process_tree",
                "instance_id": instance_id, "t_mono_ns": start, "t_utc_ns": utc,
                "read_duration_ns": time.monotonic_ns() - start,
                "root_pid": pid, "skipped_processes": sum(reasons.values()), "skipped_reasons": dict(reasons), "processes": records,
            }) + "\n")
            stream.flush()
            deadline = max(deadline + period_ns, time.monotonic_ns())
            stop.wait(max(0, deadline - time.monotonic_ns()) / 1e9)
