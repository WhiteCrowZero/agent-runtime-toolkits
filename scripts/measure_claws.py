"""Paired local HTTP Gateway probes. Run under scripts/with_cgroup.sh on Linux."""
import argparse
import http.client
import json
import os
from pathlib import Path
import resource
import select
import socket
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
PROGRAMS = {"zeroclaw": "target/release/zeroclaw", "picoclaw": "build/picoclaw-linux-amd64"}
MODES = {"off": 0, "light1000": 1000, "light200": 200, "light100": 100, "standard200": 0}
HOST = "127.0.0.1"


def configure(name, home, binary, port):
    env = dict(HOME=str(home), PATH=os.environ["PATH"], ART_CGROUP_PARENT=os.environ["ART_CGROUP_PARENT"])
    if name == "zeroclaw":
        cfg = home / ".zeroclaw"
        cfg.mkdir()
        (cfg / "config.toml").write_text(
            'schema_version = 1\ndefault_provider = "custom:http://127.0.0.1:1/v1"\ndefault_model = "local"\n'
            f'[gateway]\nhost = "{HOST}"\nport = {port}\n'
        )
        env["ZEROCLAW_CONFIG_DIR"] = str(cfg)
        return [binary, "gateway", "start", "--host", HOST, "--port", str(port)], env
    cfg = home / ".picoclaw"
    cfg.mkdir()
    (cfg / "config.json").write_text(json.dumps(dict(gateway=dict(host=HOST, port=port),
                                                   heartbeat=dict(enabled=False))))
    env["PICOCLAW_HOME"] = str(cfg)
    return [binary, "gateway", "--allow-empty", "--host", HOST], env


def observe(path, group, pid):
    """Run the production host collectors independently of the HTTP client's GIL."""
    from agent_runtime_toolkits.archive.store import RunArchive
    from agent_runtime_toolkits.collectors.harness_session import HarnessSession
    from agent_runtime_toolkits.collectors.session import summarize
    from agent_runtime_toolkits.collectors.light import summarize_light

    archive = RunArchive(path, "gateway", path.name)
    session = HarnessSession(archive, "gateway", path, None, 200, [], "standard", False)
    session.control.mkdir(parents=True)
    sources = session.sources
    session.start_host(pid, group)
    print("ready", flush=True)
    sys.stdin.read()
    session.finish()
    end = time.monotonic_ns()
    results = {}
    for name, (file, _) in sources.workers.items():
        if name == "light":
            q = summarize_light(file, sources.start_ns, end, 200)
        else:
            interval = sources.interval_for(name)
            q = summarize(file, session.issues, name, interval, sources.start_ns, end)
        cpu = sources.cpu_ns[name] + (sources.audit_stats.get("cpu_ns", 0) if name == "host" else 0)
        results[name] = dict(q, collector_cpu_ns=cpu, written_bytes=file.stat().st_size)
    if session.issues or not all(q["coverage"] >= .95 and (q["max_gap_ns"] or 0) <= sources.interval_for(k) * 3_000_000
                                 for k, q in results.items()):
        raise RuntimeError(f"Invalid host samples {session.issues}")
    report = dict(sources=results, peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
                  process_cpu_ns=time.process_time_ns())
    (path / "host.json").write_text(json.dumps(report) + "\n")


def health(client):
    start = time.monotonic_ns()
    client.request("GET", "/health")
    response = client.getresponse()
    body = response.read()
    elapsed = time.monotonic_ns() - start
    if response.status != 200 or not isinstance(json.loads(body), dict):
        raise RuntimeError(f"Bad health response {response.status}")
    return elapsed


def probe(proc, port, name, mode, path, args):
    client = http.client.HTTPConnection(HOST, port, timeout=3)
    spans, latencies = [], []
    group = Path(os.environ["ART_CGROUP_PARENT"]) / f"art-target-{proc.pid}"
    observer = None
    try:
        deadline = time.monotonic() + 15
        while True:
            if proc.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError(f"{name} failed to start")
            try:
                health(client)
                break
            except ConnectionRefusedError:
                client.close()
                time.sleep(.02)
        pid = int(Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text())
        if str(pid) not in (group / "cgroup.procs").read_text().split():
            raise RuntimeError("Gateway outside target group")
        if mode == "standard200":
            observer = subprocess.Popen([sys.executable, __file__, "_observe", path, group, str(pid)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            if not select.select([observer.stdout], [], [], 15)[0] or observer.stdout.readline() != b"ready\n":
                raise RuntimeError("Host sampler did not start")
        for i in range(args.rounds + 1):
            start = time.monotonic_ns()
            time.sleep(args.idle_seconds)
            spans.append(dict(phase="idle", session_id="http", start_mono_ns=start, end_mono_ns=time.monotonic_ns()))
            if i == args.rounds:
                break
            start = time.monotonic_ns()
            for _ in range(args.burst):
                latencies.append(health(client))
            spans.append(dict(phase="episode", session_id="http", episode_id=str(i),
                              start_mono_ns=start, end_mono_ns=time.monotonic_ns()))
        if proc.poll() is not None:
            raise RuntimeError("Unexpected Gateway exit")
    finally:
        client.close()
        if observer:
            observer.stdin.close()
            observer.stdout.close()
            try:
                if observer.wait(timeout=15):
                    raise RuntimeError("Host sampler failed")
            except subprocess.TimeoutExpired:
                observer.kill()
                observer.wait()
                raise
    return spans, latencies


def run(root, name, mode, pair, args):
    path = root / f"{name}-{pair}-{mode}"
    binary = args.harnesses.resolve() / name / PROGRAMS[name]
    with tempfile.TemporaryDirectory() as home:
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            port = sock.getsockname()[1]
        command, env = configure(name, Path(home), binary, port)
        with subprocess.Popen([args.reader.resolve(), path, str(MODES[mode]), "--cgroup", "--", *command],
                              env=env, cwd=home, stdout=subprocess.DEVNULL, stdin=subprocess.DEVNULL) as proc:
            try:
                spans, latency = probe(proc, port, name, mode, path, args)
            finally:
                proc.terminate()
                try:
                    status = proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    for child in Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split():
                        os.kill(int(child), 9)
                    raise
    report = json.loads((path / "report.json").read_bytes())
    if (status not in (0, 143) or report["exit_code"] != status or report["scope"] != "cgroup_v2"
            or report["errors"] or report["oom_kill"] or report["interval_ms"] != MODES[mode]):
        raise RuntimeError(f"Invalid Gateway accounting {path}")
    (path / "spans.jsonl").write_text("".join(json.dumps(span) + "\n" for span in spans))
    (path / "latency.json").write_text(json.dumps(latency) + "\n")
    sources = {}
    if mode == "standard200":
        sources = json.loads((path / "host.json").read_bytes())["sources"]
    row = dict(harness=name, pair=pair, mode=mode, requests=len(latency),
               median_ns=statistics.median(latency), p95_ns=sorted(latency)[(95 * len(latency)-1)//100],
               burst_ns=sum(s["end_mono_ns"] - s["start_mono_ns"] for s in spans if s["phase"] == "episode"),
               periodic_cpu_ns=report["sampler_cpu_ns"] + sum(q["collector_cpu_ns"] for q in sources.values()),
               sample_bytes=report["written_bytes"] + sum(q["written_bytes"] for q in sources.values()), **report)
    print(path.name, row["requests"], round(row["median_ns"]/1e6, 3), round(row["periodic_cpu_ns"]/1e6, 2),
          flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reader", type=Path, default=ROOT / ".build/art-light")
    parser.add_argument("--harnesses", type=Path, default=ROOT.parent / "harnesses")
    parser.add_argument("--variants", choices=MODES, nargs="+", default=list(MODES))
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--idle-seconds", type=float, default=2)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--burst", type=int, default=300)
    args = parser.parse_args()
    if "off" not in args.variants or len(set(args.variants)) != len(args.variants):
        parser.error("Use unique variants including off for paired comparisons")
    if min(args.pairs, args.idle_seconds, args.rounds, args.burst) <= 0 or not os.getenv("ART_CGROUP_PARENT"):
        parser.error("Use with_cgroup.sh and positive counts")
    root = args.output.resolve()
    root.mkdir(mode=0o700)
    with (root / "journal.jsonl").open("x") as journal:
        for pair in range(args.pairs):
            offset = pair % len(args.variants)
            order = args.variants[offset:] + args.variants[:offset]
            for name in PROGRAMS:
                for mode in order:
                    row = run(root, name, mode, pair, args)
                    journal.write(json.dumps(row) + "\n")
                    journal.flush()
    from measure_gateway import analyze_run
    from claw_report import report
    for path in root.glob("*/light.jsonl"):
        analyze_run(path.parent)
    (root / "summary.json").write_text(json.dumps(report(root), indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["_observe"]:
        observe(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]))
    else:
        main()
