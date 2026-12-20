"""Run fixed local controls with independent observations. No online calls."""

import argparse
import json
from pathlib import Path
from statistics import median
from uuid import uuid4

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.calibration_runner import DEFAULT_BENCHMARK_ROOT, _stat_value, run_calibration
from agent_runtime_toolkits.config import (
    Collection,
    ExperimentConfig,
    Instance,
    Resources,
)

ROOT = Path(__file__).resolve().parents[1]
# task, CPU millicores, memory MiB, timeout seconds, expected termination
CASES = [
    ("idle", 1000, 256, 30, "completed"),
    ("cpu-fixed", 1000, 256, 30, "completed"),
    ("cpu-fixed", 500, 256, 30, "completed"),
    ("memory-hold", 1000, 256, 30, "completed"),
    ("concurrent-tasks", 1000, 256, 30, "completed"),
    ("short-children", 1000, 256, 30, "completed"),
    ("io-fixed", 1000, 256, 30, "completed"),
    ("sampling-window", 1000, 256, 1, "timeout"),
    ("memory-hold", 1000, 48, 30, "oom_killed"),
]


def compare(expected, actual, tolerance):
    delta = actual - expected
    return dict(
        reference=expected,
        observed=actual,
        delta=delta,
        relative_error=delta / expected if expected else None,
        within_tolerance=abs(delta) <= abs(expected) * tolerance if expected else delta == 0,
    )


def metrics(folder, task, cpu, outcome, idle):
    def read(name):
        return json.loads((folder / name).read_bytes())

    before, after = read("cgroup-start.json"), read("cgroup-end.json")
    receipt = read("control/receipt.json")
    points = [json.loads(line) for line in (folder / "control/samples.raw.jsonl").read_bytes().splitlines()]
    points = [p for p in points if receipt["started_ns"] <= p["t_mono_ns"] <= receipt["finished_ns"]]
    events = [json.loads(line) for line in (folder / "control/stdout.log").read_bytes().splitlines()]

    def delta(file, key):
        return _stat_value(after, file, key) - _stat_value(before, file, key)

    total = 1000 * delta("cpu.stat", "usage_usec")
    checks = {}
    row = dict(
        checks=checks,
        measured_points=len(points),
        cpu_ns=total,
        child_cpu_ns=receipt["child_cpu_ns"],
        supervisor_cpu_ns=receipt["supervisor_cpu_ns"],
    )
    if task == "idle":
        row["idle_cpu_ns"] = total - receipt["child_cpu_ns"]
    elif task in ("cpu-fixed", "short-children"):
        adjusted = total - idle
        row.update(idle_cpu_ns=idle, throttled=delta("cpu.stat", "nr_throttled"))
        if task == "cpu-fixed":
            # Both clocks cover the whole child lifetime, including Python startup.
            row["loop_cpu_ns"] = events[-1]["process_cpu_ns"]
            checks["work_cpu_ns"] = compare(receipt["child_cpu_ns"], adjusted, 0.05)
            if cpu < 1000:
                checks["throttling"] = compare(1, int(row["throttled"] > 0), 0)
        else:
            # getrusage includes children reaped by the workload, even if no sample saw their PIDs.
            checks["children_cpu_ns"] = compare(
                receipt["child_cpu_ns"], total - receipt["supervisor_cpu_ns"], 0.10
            )
    elif outcome == "oom_killed":
        checks["oom_kills"] = compare(1, delta("memory.events", "oom_kill"), 0)
    elif task == "memory-hold":
        values = {}
        for event, end in zip(events, events[1:] + [{"t_mono_ns": receipt["finished_ns"]}]):
            values[event["phase"]] = median(
                _stat_value(p, "memory.stat", "anon")
                for p in points
                if event["t_mono_ns"] < p["t_mono_ns"] < end["t_mono_ns"]
            )
        row["anon_bytes"] = values
        row["kernel_peak_bytes"] = int(after["files"]["memory.peak"]["text"])
        for phase in ("baseline", "released"):
            checks["holding_minus_" + phase] = compare(
                events[1]["touched_bytes"], values["holding"] - values[phase], 0.05
            )
    elif task == "concurrent-tasks":
        # One supervisor and one child running the fixture.
        processes = 2 + events[0]["child_processes"]
        threads = processes + events[0]["extra_threads"]
        for key, reference in (("process_count", processes), ("thread_count", threads)):
            checks[key] = compare(reference, max(p[key] for p in points), 0)
        checks["tasks"] = compare(threads, max(int(p["files"]["pids.current"]["text"]) for p in points), 0)
    elif task == "io-fixed":
        row["application_bytes"] = {key: events[-1][key] for key in ("written_bytes", "read_bytes")}

        def writes(point):
            return sum(
                int(token.split("=")[1])
                for token in point["files"]["io.stat"]["text"].split()
                if token.startswith("wbytes=")
            )

        row["block_write_bytes"] = writes(after) - writes(before)
        row["block_minus_application_bytes"] = row["block_write_bytes"] - events[-1]["written_bytes"]
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", type=Path, default=ROOT / "runs")
    parser.add_argument("--interval-ms", type=int, default=50)
    args = parser.parse_args()
    if args.interval_ms < 1:
        parser.error("Expected a positive sample interval")
    path = args.data_root / "collector-checks" / "studies" / uuid4().hex
    path.mkdir(parents=True)
    print(path, flush=True)
    idle = None
    failed = 0
    with (path / "report.jsonl").open("x") as report:
        for task, cpu, memory, timeout, expected in CASES:
            config = ExperimentConfig(
                1,
                "collector-checks",
                task,
                "local",
                timeout,
                Resources(cpu, memory, 0, 64),
                Collection("diagnostic", args.interval_ms, "metadata"),
                (Instance("workload", "calibration"),),
            )
            run = run_calibration(config, args.data_root, DEFAULT_BENCHMARK_ROOT, "python:3.12-slim")
            archive = RunArchive.open(args.data_root, run["reference"])
            archive.verify()
            result = run["result"]
            row = dict(
                reference=archive.reference,
                task=task,
                cpu_millis=cpu,
                expected=expected,
                outcome=result["execution_status"],
                coverage=result["coverage"],
                collection_status=result["collection_status"],
                validation=result["validation_status"],
                errors=result["errors"],
            )
            try:
                row.update(metrics(archive.path / "instances/workload", task, cpu, expected, idle))
                if task == "idle":
                    idle = row["idle_cpu_ns"]
                row["passed"] = (
                    row["outcome"] == expected
                    and row["collection_status"] == "complete"
                    and (expected != "completed" or row["validation"] == "passed")
                    and all(c["within_tolerance"] for c in row["checks"].values())
                )
            except (KeyError, IndexError, OSError, ValueError, TypeError) as exc:
                row.update(passed=False, error=str(exc))
            print(task, row["outcome"], row["passed"], row.get("error", row.get("checks")), flush=True)
            report.write(json.dumps(row) + "\n")
            report.flush()
            failed += not row["passed"]
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
