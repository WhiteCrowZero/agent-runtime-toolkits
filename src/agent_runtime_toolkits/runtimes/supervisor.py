"""Minimal, deterministic container-side process supervisor."""


SUPERVISOR = r"""
import json
import resource
import subprocess
import sys
import time
from pathlib import Path

control = Path("/control")
timeout_s = int(sys.argv[1])
case = sys.argv[2]

def signal_file(name, document):
    target = control / name
    temporary = control / (name + ".tmp")
    temporary.write_text(json.dumps(document), encoding="utf-8")
    temporary.replace(target)

def wait_for(name, timeout):
    deadline = time.monotonic() + timeout
    while not (control / name).exists():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.025)
    return True

def run():
    signal_file("ready.json", {"supervisor_pid": 1})
    if not wait_for("start", 35):
        return 125
    started = time.monotonic_ns()
    overhead = time.process_time_ns()
    termination = None
    with (control / "stdout.log").open("wb", buffering=0) as stdout, \
            (control / "stderr.log").open("wb", buffering=0) as stderr:
        process = subprocess.Popen(
            (sys.executable, "/fixture/workload.py", case, *sys.argv[3:]), cwd="/tmp",
            stdout=stdout, stderr=stderr,
        )
        signal_file("started.json", {"child_pid": process.pid, "t_mono_ns": started})
        try:
            exit_code = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            termination = "timeout"
            process.terminate()
            try:
                exit_code = process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                exit_code = process.wait()
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    signal_file("receipt.json", {
        "child_cpu_ns": round((child.ru_utime + child.ru_stime)*1e9),
        "supervisor_cpu_ns": time.process_time_ns()-overhead,
        "exit_code": exit_code, "termination": termination,
        "started_ns": started, "finished_ns": time.monotonic_ns(),
    })
    wait_for("release", 40)
    return 0

raise SystemExit(run())
"""
