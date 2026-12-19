"""Bounded work per sample, with no descendant discovery or SDK callbacks."""
from contextlib import ExitStack
import json
import os
import time
from pathlib import Path

PAGE = os.sysconf("SC_PAGE_SIZE")
HZ = os.sysconf("SC_CLK_TCK")


def read_root(pid):
    fields = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b") ")[2].split()
    if fields[0] in (b"Z", b"X"):
        raise ProcessLookupError(pid)
    return dict(pid=pid, start_ticks=int(fields[19]), rss_bytes=int(fields[21]) * PAGE,
                cpu_us=(int(fields[11]) + int(fields[12])) * 1_000_000 // HZ)


def sample_light(pid, path, stop, interval_ms, group=None):
    """Buffer writes and skip missed deadlines instead of catching up in a burst."""
    if type(interval_ms) is not int or interval_ms < 1:
        raise ValueError("Invalid interval")
    period = interval_ms * 1_000_000
    deadline = time.monotonic_ns()
    flush_at = deadline + 5_000_000_000
    identity = None
    with path.open("x", encoding="ascii") as stream, ExitStack() as files:
        if group is not None:
            cpu_fd = files.enter_context((group/"cpu.stat").open("rb", buffering=0)).fileno()
            memory_fd = files.enter_context((group/"memory.current").open("rb", buffering=0)).fileno()
        while not stop.is_set():
            start = time.monotonic_ns()
            if stop.is_set():
                break
            if group is None:
                try:
                    row = read_root(pid)
                except (FileNotFoundError, ProcessLookupError):
                    break
                if identity is not None and row["start_ticks"] != identity:
                    raise RuntimeError("PID reused")
                identity = row["start_ticks"]
                row["scope"] = "root_pid"
            else:
                fields = os.pread(cpu_fd, 4096, 0).splitlines()
                usage = next((line[11:] for line in fields if line.startswith(b"usage_usec ")), None)
                if usage is None:
                    raise ValueError("Missing cpu.stat usage_usec")
                row = dict(scope="cgroup_v2", memory_current_bytes=int(os.pread(memory_fd, 64, 0)),
                           cpu_us=int(usage))
            row.update(t_mono_ns=start, read_duration_ns=time.monotonic_ns() - start)
            stream.write(json.dumps(row, separators=(",", ":")) + "\n")
            if start >= flush_at:
                stream.flush()
                flush_at = start + 5_000_000_000
            now = time.monotonic_ns()
            deadline += max(1, (now - deadline) // period + 1) * period
            stop.wait((deadline - now) / 1e9)


def summarize_light(path, start, end, interval_ms):
    peak = previous = gap = identity = None
    count = duration = 0
    with path.open("rb") as stream:
        for line in stream:
            point = json.loads(line)
            ts = point["t_mono_ns"]
            key = (point["scope"], point.get("pid"), point.get("start_ticks"))
            memory = point[{"root_pid": "rss_bytes", "cgroup_v2": "memory_current_bytes"}[key[0]]]
            if identity is not None and (key != identity or ts <= previous):
                raise ValueError("Changed light sample identity or time regression")
            if any(type(v) is not int or v < 0 for v in (memory, point["cpu_us"], ts, point["read_duration_ns"])):
                raise ValueError("Invalid light counters")
            if ts < start or ts > end:
                raise ValueError("Light sample outside observation interval")
            gap = max(gap or 0, ts - (previous or start))
            previous, identity = ts, key
            peak = max(peak or 0, memory)
            duration += point["read_duration_ns"]
            count += 1
    if type(interval_ms) is not int or interval_ms < 1:
        raise ValueError("Invalid interval")
    period = interval_ms * 1_000_000
    expected = max(1, (end - start) // period)
    return dict(samples=count, measured=count, scope_identity=identity and list(identity),
                window_start_ns=start, window_end_ns=end, interval_ms=interval_ms,
                coverage=min(1.0, count / expected), max_gap_ns=max(gap or 0, end - (previous or start)),
                read_duration_ns=duration, sampled_peak_bytes=peak)
