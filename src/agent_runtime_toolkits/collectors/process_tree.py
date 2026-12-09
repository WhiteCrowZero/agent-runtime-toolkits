"""Sample a launched process and its descendants with psutil."""

import json
from pathlib import Path
from threading import Event
import time

import psutil


def sample_process_tree(pid: int, path: Path, stop: Event, interval_ms: int) -> None:
    root = psutil.Process(pid)
    period = interval_ms / 1000
    with path.open("x", encoding="utf-8") as stream:
        while not stop.is_set() and root.is_running():
            start = time.monotonic_ns()
            records = []
            skipped = 0
            for process in (root, *root.children(recursive=True)):
                try:
                    with process.oneshot():
                        cpu = process.cpu_times()
                        records.append({
                            "pid": process.pid, "parent_pid": process.ppid(), "name": process.name(),
                            "create_time_s": process.create_time(), "cpu_usec": round((cpu.user + cpu.system) * 1_000_000),
                            "rss_bytes": process.memory_info().rss, "thread_count": process.num_threads(),
                        })
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    skipped += 1
            stream.write(json.dumps({
                "source": "psutil", "scope": "harbor_host_process_tree", "t_mono_ns": start,
                "root_pid": pid, "skipped_processes": skipped, "processes": records,
            }) + "\n")
            stream.flush()
            stop.wait(max(0, period - (time.monotonic_ns() - start) / 1_000_000_000))
