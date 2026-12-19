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
        if not select.select([proc.stdout], [], [], 45)[0]:
            raise TimeoutError("Pi RPC timed out")
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("Pi RPC closed before response")
        packet = json.loads(line)
        if not packet.get("success") or packet.get("command") != "get_state":
            raise RuntimeError("Unexpected Pi RPC response")
        return clock() - begin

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
    result = dict(report, rpc_count=len(latency), rpc_median_ns=statistics.median(latency),
                  rpc_p95_ns=sorted(latency)[(len(latency)*95 - 1)//100])
    (path / "rpc.json").write_text(json.dumps(dict(result, latency_ns=latency)) + "\n")
    print(path.name, json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reader", type=Path, required=True)
    parser.add_argument("--pi", type=Path, default=ROOT.parent / "harnesses/pi")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--idle-seconds", type=int, default=30)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--burst", type=int, default=100)
    parser.add_argument("--pairs", type=int, default=1)
    args = parser.parse_args()
    if min(args.idle_seconds, args.rounds, args.burst, args.pairs) < 1 or not os.getenv("ART_CGROUP_PARENT"):
        parser.error("Use with_cgroup.sh and positive durations and counts")
    root = args.output.resolve()
    root.mkdir(mode=0o700)
    for n in range(args.pairs):
        for interval in ((0, 1000) if n % 2 == 0 else (1000, 0)):
            run(args.reader.resolve(), args.pi.resolve(), root / f"{n}-{interval}", interval,
                args.idle_seconds, args.rounds, args.burst)


if __name__ == "__main__":
    main()
