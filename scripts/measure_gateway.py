"""Offline resident Pi RPC calibration. No inference, task adapter or SDK hooks."""
import argparse
import json
import os
from pathlib import Path
import select
import statistics
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]


def run(binary, pi, path, interval, seconds, rounds, burst):
    cli = ["node", "--import", "tsx", "packages/coding-agent/src/cli.ts", "--mode", "rpc",
           "--no-session", "--no-tools", "--no-extensions", "--no-skills",
           "--no-prompt-templates", "--no-themes"]
    env = dict(os.environ, PI_OFFLINE="1", PI_CODING_AGENT_DIR=str(path.parent / "pi-home"))
    spans, latency = [], []
    clock = time.monotonic_ns

    def span(phase, start, **extra):
        spans.append(dict(phase=phase, session_id="rpc", start_mono_ns=start, end_mono_ns=clock(), **extra))

    def request():
        begin = clock()
        proc.stdin.write(b'{"type":"get_state"}\n')
        proc.stdin.flush()
        # Exactly one outstanding query. Read chunks, not individual bytes
        # from an unbuffered pipe, and apply the timeout to the entire frame.
        line = bytearray()
        while not line.endswith(b"\n"):
            remaining = 45 - (clock() - begin) / 1e9
            if remaining <= 0 or not select.select([proc.stdout], [], [], remaining)[0]:
                raise TimeoutError("Pi RPC timed out")
            chunk = proc.stdout.read(65536)
            if not chunk:
                raise RuntimeError("Pi RPC closed before response")
            line.extend(chunk)
            if len(line) > 1024 * 1024:
                raise RuntimeError("Unexpected Pi RPC frame size")
        elapsed = clock() - begin
        packet = json.loads(line)
        if not packet.get("success") or packet.get("command") != "get_state":
            raise RuntimeError("Unexpected Pi RPC response")
        return elapsed

    def idle():
        begin = clock()
        time.sleep(seconds)
        span("idle", begin)

    start = clock()
    with subprocess.Popen([binary, path, str(interval), "--cgroup", "--", *cli], cwd=pi,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, bufsize=0) as proc:
        try:
            request()
            span("initialize", start)
            idle()
            for episode in range(rounds):
                begin = clock()
                for _ in range(burst):
                    latency.append(request())
                span("episode", begin, episode_id=str(episode))
                idle()
        finally:
            proc.stdin.close()
            try:
                status = proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
    if status:
        raise RuntimeError(f"Reader or RPC process failed ({status})")
    (path / "spans.jsonl").write_text("".join(json.dumps(s) + "\n" for s in spans))
    report = json.loads((path / "report.json").read_text())
    if report["errors"] or report["scope"] != "cgroup_v2" or report["oom_kill"]:
        raise RuntimeError("Invalid gateway accounting")
    result = dict(report, rpc_count=len(latency), rpc_median_ns=statistics.median(latency),
                  rpc_p95_ns=sorted(latency)[(len(latency)*95 - 1)//100])
    (path / "rpc.json").write_text(json.dumps(dict(result, latency_ns=latency)) + "\n")
    print(path.name, json.dumps(result), flush=True)


def analyze_run(path):
    # Import the analysis dependencies only once all measured processes have exited.
    from agent_runtime_toolkits.collectors.lifecycle import MemorySeries, lifecycle
    from agent_runtime_toolkits.collectors.light import summarize_light

    metadata = json.loads((path / "report.json").read_bytes())
    samples = path / "light.jsonl"
    quality = summarize_light(samples, metadata["window_start_ns"], metadata["window_end_ns"],
                              metadata["interval_ms"])
    if (quality["samples"] != metadata["samples"] or quality["max_gap_ns"] != metadata["max_gap_ns"]
            or samples.stat().st_size != metadata["written_bytes"] or quality["coverage"] < .95
            or quality["max_gap_ns"] > metadata["interval_ms"] * 3_000_000
            or quality["scope_identity"][0] != "cgroup_v2"):
        raise ValueError("Gateway sample coverage or counters invalid")
    spans = [json.loads(line) for line in (path / "spans.jsonl").read_bytes().splitlines()]
    report = dict(quality=quality, lifecycle=lifecycle(spans, MemorySeries.load(samples)))
    (path / "analysis.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reader", type=Path, required=True)
    parser.add_argument("--pi", type=Path, default=ROOT.parent / "harnesses/pi")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--idle-seconds", type=int, default=30)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--burst", type=int, default=100)
    parser.add_argument("--interval-ms", type=int, default=200)
    parser.add_argument("--pairs", type=int, default=1)
    args = parser.parse_args()
    if min(args.idle_seconds, args.rounds, args.burst, args.pairs, args.interval_ms) < 1 or not os.getenv("ART_CGROUP_PARENT"):
        parser.error("Use with_cgroup.sh and positive durations and counts")
    root = args.output.resolve()
    root.mkdir(mode=0o700)
    for n in range(args.pairs):
        for interval in ((0, args.interval_ms) if n % 2 == 0 else (args.interval_ms, 0)):
            run(args.reader.resolve(), args.pi.resolve(), root / f"{n}-{interval}", interval,
                args.idle_seconds, args.rounds, args.burst)
    for n in range(args.pairs):
        analyze_run(root / f"{n}-{args.interval_ms}")


if __name__ == "__main__":
    main()
