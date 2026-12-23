"""Independent, fixed-only idle probe. Runs in the initial delegation leaf."""

import json
import sys
import time
from pathlib import Path

from ..collectors.scope import counters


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
            time.sleep(1)  # Exclude the initial readiness probe.
            rows = []
            origin = time.monotonic()
            for i in range(state["idle_seconds"] + 1):
                if i:
                    time.sleep(max(0, origin + i - time.monotonic()))
                rows.append({"harness": counters(h), "observer": counters(observer)})
            (folder / "idle.json").write_text(json.dumps(rows))
        if state["harness"] == "zeroclaw":
            (folder / "submitted").write_text(str(time.monotonic_ns()))
        fifo.write((home / "input").read_text() if state["harness"] == "zeroclaw" else "go")


if __name__ == "__main__":
    probe(Path(sys.argv[1]))
