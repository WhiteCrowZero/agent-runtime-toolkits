"""Independent, fixed-only idle probe. Runs in the initial delegation leaf."""

import ctypes
import json
import os
import sys
import time
from pathlib import Path


def idle_point(group):
    # The baseline probe itself must not poll PSI or walk the whole group.
    t = time.monotonic_ns()
    cpu = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    return {"t_mono_ns": t, "cpu.stat": {"usage_usec": int(cpu["usage_usec"])},
            "memory.current": int((group / "memory.current").read_text())}


def ready(home, harness):
    if (home / "ready").exists():
        return True
    for pid in (harness / "cgroup.procs").read_text().split():
        try:
            # ZeroClaw blocks on reading the REPL FIFO. Check thread wait channels.
            if not Path("/proc", pid, "fd/0").samefile(home / "gate"):
                continue
            for task in Path("/proc", pid, "task").iterdir():
                if "pipe_read" in (task / "wchan").read_text():
                    return True
        except OSError:
            continue
    return False


def probe(folder):
    state = json.loads((folder / "state.json").read_bytes())
    h = Path(state["scope"]["path"])
    observer = Path(state["observer"])
    home = folder / "home"
    with (home / "gate").open("w") as fifo:
        deadline = time.monotonic() + 30
        while not ready(home, h):
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        else:
            # The parent execs the C meter, retaining its PID. Count all its threads.
            clock = ctypes.c_int()
            available = ctypes.CDLL(None).clock_getcpuclockid(os.getppid(), ctypes.byref(clock)) == 0
            time.sleep(1)  # Exclude the initial readiness probe.
            rows = []
            origin = time.monotonic()
            for i in range(state["idle_seconds"] + 1):
                if i:
                    time.sleep(max(0, origin + i - time.monotonic()))
                point = {"harness": idle_point(h), "observer": idle_point(observer)}
                if available and i in (0, state["idle_seconds"]):
                    point["meter_cpu_ns"] = time.clock_gettime_ns(clock.value)
                rows.append(point)
            (folder / "idle.json").write_text(json.dumps(rows))
        if state["harness"] == "zeroclaw":
            point = idle_point(h)
            (folder / "submitted").write_text(json.dumps(
                dict(t_mono_ns=point["t_mono_ns"], cpu_us=point["cpu.stat"]["usage_usec"],
                     memory_bytes=point["memory.current"])))
        fifo.write((home / "input").read_text() if state["harness"] == "zeroclaw" else "go")


if __name__ == "__main__":
    probe(Path(sys.argv[1]))
