"""Offline A-side screen for two independent fixed-SSE batches on one WSL host."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from agent_runtime_toolkits.remote.calibration import change
from agent_runtime_toolkits.remote.evidence import check_run, lines
from agent_runtime_toolkits.remote.summary import distribution
from agent_runtime_toolkits.workloads.base import read


def load(path):
    plan = read(path / "plan.json")
    if (plan["mode"] != "fixed_sse" or plan["lifecycle"] != "isolated" or plan.get("idle_seconds")
            or plan["collection"]["edge_profile"] != "full" or not plan["collection"]["server_metrics"]):
        raise ValueError(f"Expected isolated full fixture with server metrics: {path}")
    rows = {}
    previous_end = 0
    for item in lines(path / "batch.jsonl"):
        case = item["case"]
        if case in rows or case not in plan["cases"]:
            raise ValueError(f"Use fresh batches without retries: {path} {case}")
        row = check_run(path, plan, item)
        if not (row["archive_ok"] and row["collection_complete"] and row.get("verified")
                and row["execution_status"] == "completed" and row["model_http_status"] == [200, 200]
                and row["tools"] and not row["tool_failures"]):
            raise ValueError(f"Check execution, cgroup, sampling and fixture work: {path} {case}")
        root = path / row["reference"]
        env = read(root / "environment.json")
        row["edge_boot"] = env["edge"]["boot_id"]
        row["server_boot"] = env["server"]["boot_id"]
        row["actions"] = [tool["action"] for tool in lines(root / "tools.jsonl")]
        row["start"] = env["server"]["mono_ns"]
        samples = lines(root / "remote/system.jsonl")
        if len(samples) < 2 or not row["edge_boot"] or not row["server_boot"]:
            raise ValueError(f"Missing clock evidence: {root}")
        row["end"] = samples[-1]["t_mono_ns"]
        if not 0 < row["harness_wall_ns"] <= row["end"] - row["start"]:
            raise ValueError(f"Inconsistent timing: {root}")
        if row["start"] < previous_end:
            raise ValueError(f"Overlapping or out-of-order cases: {path}")
        previous_end = row["end"]
        rows[case] = row
    if not rows:
        raise ValueError(f"Empty batch: {path}")
    return plan, rows


def exposure_window(row, peers):
    return sum(max(0, min(row["end"], p["end"]) - max(row["start"], p["start"])) for p in peers)


def exposure(row, peers):
    # B's dispatch-to-upload interval contains A's process, plus setup and transport.
    # Attribute all possible non-overlap to A first. Never subtract clocks across VMs.
    outside = row["end"] - row["start"] - exposure_window(row, peers)
    return max(0, 100 * (1 - outside / row["harness_wall_ns"]))


def screen(paths):
    results = []
    groups = defaultdict(lambda: defaultdict(list))
    seen = set()
    references = {}
    for offset in range(0, len(paths), 4):
        batch = [load(p) for p in paths[offset:offset+4]]
        servers = set()
        devices = [set(), set()]
        for i, (plan, rows) in enumerate(batch):
            if plan["batch_id"] in seen:
                raise ValueError("Use each batch only once")
            seen.add(plan["batch_id"])
            servers.update(r["server_boot"] for r in rows.values())
            devices[i % 2].update(r["edge_boot"] for r in rows.values())
        if len(servers) != 1 or any(len(d) != 1 for d in devices) or devices[0] == devices[1]:
            raise ValueError("Expected two distinct, stable VM boots and one WSL boot per round")
        for i in (0, 1):
            other = [r for j, (_, rows) in enumerate(batch) if j != i for r in rows.values()]
            if any(exposure_window(r, other) for r in batch[i][1].values()):
                raise ValueError("Solo baseline overlaps another batch")
            before, solo = batch[i]
            after, both = batch[i+2]
            if dict(before, batch_id=after["batch_id"]) != after or solo.keys() != both.keys():
                raise ValueError(f"A{i+1}: solo and concurrent plans or dispatched cases differ")
            signature = (dict(before, batch_id=None), devices[i], servers)
            if references.setdefault(i, signature) != signature:
                raise ValueError(f"A{i+1}: compare different plans or boots separately")
            for case, row in both.items():
                ref = solo[case]
                if row["actions"] != ref["actions"] or row["runtime"] != ref["runtime"]:
                    raise ValueError(f"A{i+1} {case}: fixture work or runtime changed")
                coverage = exposure(row, batch[3-i][1].values())
                delta = {k: change(ref[k], row[k]) for k in
                         ("cpu_us", "kernel_peak_bytes", "harness_wall_ns", "sampler_max_gap_ns")}
                name = f"A{i+1}/{row['workload']}/{row['harness']}"
                results.append(dict(round=offset//4+1, group=name, case=case, peer_window_min_pct=coverage,
                                    change_pct=delta))
                if coverage >= 50:
                    for k, value in delta.items():
                        groups[name][k].append(value)
    return dict(pairs=results, low_overlap=sum(r["peer_window_min_pct"] < 50 for r in results),
                change_pct={name: {k: distribution(v) for k, v in metrics.items()} for name, metrics in groups.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+", help="SOLO1 SOLO2 BOTH1 BOTH2 [repeat in groups of four]")
    args = parser.parse_args()
    if len(args.paths) % 4:
        parser.error("Expected groups of four batches")
    try:
        print(json.dumps(screen(args.paths), indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
