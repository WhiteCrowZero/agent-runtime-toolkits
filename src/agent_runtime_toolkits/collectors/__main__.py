"""Run any local command without Docker, model configuration or injected SDK code."""
import argparse
import json
from pathlib import Path
import resource
import subprocess
from threading import Event, Thread
import time

from .light import sample_light, summarize_light


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--interval-ms", type=int, default=1000, help="0 disables periodic sampling")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.interval_ms < 0:
        parser.error("expected a command and a nonnegative interval")
    args.output.mkdir(mode=0o700)
    path = args.output / "light.jsonl"
    stop = Event()
    report = {"interval_ms": args.interval_ms, "scope": "root_pid"}

    def measure(pid):
        cpu = time.thread_time_ns()
        try:
            sample_light(pid, path, stop, args.interval_ms)
        except (OSError, ValueError, RuntimeError) as exc:
            report["sampling_error"] = type(exc).__name__
        finally:
            report["sampler_cpu_ns"] = time.thread_time_ns() - cpu

    cpu = time.process_time_ns()
    start = time.monotonic_ns()
    with subprocess.Popen(command) as child:
        worker = Thread(target=measure, args=(child.pid,))
        if args.interval_ms:
            worker.start()
        try:
            status = child.wait()
        finally:
            end = time.monotonic_ns()
            stop.set()
            if worker.ident is not None:
                worker.join()
    report.update(exit_code=status, wall_ns=end - start, observer_cpu_ns=time.process_time_ns() - cpu,
                  observer_peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
    if path.exists():
        # Finalize after the last outstanding read.
        report.update(summarize_light(path, start, time.monotonic_ns(), args.interval_ms),
                      written_bytes=path.stat().st_size)
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    raise SystemExit(main())
