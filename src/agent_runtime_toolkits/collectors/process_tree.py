"""Sample a launched process and its descendants outside the measured tree."""

import json
import os
from pathlib import Path
from threading import Event
import time

import psutil


def _memory_fields(path: Path, names: set[str]) -> dict[str, int]:
    fields = {}
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            key, _, value = line.partition(":")
            if key in names:
                amount, unit = value.split()
                if unit == "kB":
                    fields[key] = int(amount) * 1024
    return fields


def process_memory(pid: int, proc: Path = Path("/proc")) -> dict:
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
    return {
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
        ("cgroup", lambda: next(line[3:] for line in (proc / str(pid) / "cgroup").read_text().splitlines()
                                if line.startswith("0::"))),
    ):
        try:
            info[name] = read()
        except (OSError, StopIteration) as exc:
            info[name] = None
            info[name + "_reason"] = type(exc).__name__
    if diagnostic:
        try:
            info["io"] = {k: int(v) for k, v in (line.split(":") for line in
                          (proc / str(pid) / "io").read_text().splitlines())}
        except (OSError, ValueError) as exc:
            info.update(io=None, io_reason=type(exc).__name__)
    return info


def sample_process_tree(pid: int, path: Path, stop: Event, interval_ms: int, *,
                        instance_id: str | None = None, diagnostic=False) -> None:
    try:
        root = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    period = interval_ms / 1000
    with path.open("x", encoding="utf-8") as stream:
        while not stop.is_set() and root.is_running():
            start = time.monotonic_ns()
            utc = time.time_ns()
            records = []
            skipped = 0
            try:
                children = root.children(recursive=True)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                children = []
                skipped += 1
            for process in (root, *children):
                try:
                    with process.oneshot():
                        cpu = process.cpu_times()
                        record = {
                            "pid": process.pid, "parent_pid": process.ppid(), "name": process.name(),
                            "create_time_s": process.create_time(), "cpu_usec": round((cpu.user + cpu.system) * 1_000_000),
                            "rss_bytes": process.memory_info().rss, "thread_count": process.num_threads(),
                        }
                    if instance_id is not None:
                        record.update(process_memory(process.pid))
                        record.update(identity(process.pid, diagnostic=diagnostic))
                        if not process.is_running():
                            skipped += 1
                            continue
                    records.append(record)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    skipped += 1
            stream.write(json.dumps({
                "source": "psutil", "scope": "harness_host_process_tree" if instance_id else "harbor_host_process_tree",
                "instance_id": instance_id, "t_mono_ns": start, "t_utc_ns": utc,
                "read_duration_ns": time.monotonic_ns() - start,
                "root_pid": pid, "skipped_processes": skipped, "processes": records,
            }) + "\n")
            stream.flush()
            stop.wait(max(0, period - (time.monotonic_ns() - start) / 1_000_000_000))
