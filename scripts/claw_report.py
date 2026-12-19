"""Recheck completed local gateway trials and compare each variant to its own off run."""
import argparse
import json
from pathlib import Path
from statistics import median

from agent_runtime_toolkits.collectors.lifecycle import MemorySeries, lifecycle
from agent_runtime_toolkits.collectors.light import summarize_light
from agent_runtime_toolkits.collectors.session import summarize


def read_rows(path):
    with path.open("rb") as stream:
        for line in stream:
            yield json.loads(line)


def read_trial(folder, row):
    report = json.loads((folder / "report.json").read_bytes())
    if (any(row[key] != value for key, value in report.items()) or report["errors"] or report["oom_kill"]
            or report["scope"] != "cgroup_v2" or report["exit_code"] not in (0, 143)):
        raise ValueError(f"Invalid reader report in {folder}")
    spans = list(read_rows(folder / "spans.jsonl"))
    latency = json.loads((folder / "latency.json").read_bytes())
    bursts = [s for s in spans if s["phase"] == "episode"]
    if (not latency or not bursts or row["requests"] != len(latency) or median(latency) != row["median_ns"]
            or row["p95_ns"] != sorted(latency)[(95 * len(latency) - 1) // 100]
            or row["burst_ns"] != sum(s["end_mono_ns"]-s["start_mono_ns"] for s in bursts)):
        raise ValueError("Gateway request evidence mismatch")
    interval = report["interval_ms"]
    expected = f"light{interval}" if interval else "standard200" if (folder / "host.json").exists() else "off"
    if row["mode"] != expected:
        raise ValueError("Gateway variant mismatch")
    stats = {key: row[key] for key in ("median_ns", "p95_ns", "burst_ns", "periodic_cpu_ns", "sample_bytes",
                                        "observer_cpu_ns", "observer_peak_rss_bytes", "cpu_us", "memory_peak_bytes")}
    cpu, size = report["sampler_cpu_ns"], report["written_bytes"]
    samples = None
    sources = {}
    if expected == "standard200":
        observer = json.loads((folder / "host.json").read_bytes())
        stats.update(python_peak_rss_bytes=observer["peak_rss_bytes"], python_cpu_ns=observer["process_cpu_ns"])
        sources = observer["sources"]
        if set(sources) not in ({"host", "system"}, {"host", "system", "light"}):
            raise ValueError("Missing host sources")
        for name, quality in sources.items():
            path = folder / {"host": "instances/gateway/control/host-samples.jsonl", "system": "system.jsonl",
                             "light": "instances/gateway/resources/light.jsonl"}[name]
            start, end = quality["window_start_ns"], quality["window_end_ns"]
            issues = []
            if name == "light":
                samples = path
                check = summarize_light(path, start, end, 200)
            else:
                check = summarize(path, issues, name, quality["requested_interval_ms"], start, end)
            if (issues or any(quality[k] != v for k, v in check.items())
                    or path.stat().st_size != quality["written_bytes"]):
                raise ValueError(f"Bad {name} evidence")
            cpu += quality["collector_cpu_ns"]
            size += quality["written_bytes"]
    elif interval:
        samples = folder / "light.jsonl"
        check = summarize_light(samples, report["window_start_ns"], report["window_end_ns"], interval)
        if any(check[k] != report[k] for k in ("samples", "max_gap_ns")) or size != samples.stat().st_size:
            raise ValueError("Native sample evidence mismatch")
        sources["light"] = check
    if cpu != row["periodic_cpu_ns"] or size != row["sample_bytes"]:
        raise ValueError("Observer cost mismatch")
    if sources:
        stats["min_coverage"] = min(q["coverage"] for q in sources.values())
        if stats["min_coverage"] < .95:
            raise ValueError("Insufficient sample coverage")
    if samples:
        quality = sources["light"]
        if quality["scope_identity"][0] != "cgroup_v2" or quality["max_gap_ns"] > quality["interval_ms"] * 3_000_000:
            raise ValueError("Invalid fast counter scope or gap")
        analysis = lifecycle(spans, MemorySeries.load(samples))
        stats["max_gap_ns"] = quality["max_gap_ns"]
        stats["bursts_with_samples"] = sum(bool(p["memory"]["points"]) for p in analysis["phases"]
                                            if p["phase"] == "episode")
        stats["samples"] = quality["samples"]
    return stats


def report(root):
    groups = {}
    for row in read_rows(root / "journal.jsonl"):
        name, pair, mode = row["harness"], row["pair"], row["mode"]
        if name not in ("zeroclaw", "picoclaw") or type(pair) is not int or mode not in (
                "off", "light100", "light200", "light1000", "standard200"):
            raise ValueError("Invalid trial identity")
        group = groups.setdefault(name, {}).setdefault(mode, {})
        if pair in group:
            raise ValueError("Duplicate trial")
        group[pair] = read_trial(root / f"{name}-{pair}-{mode}", row), row["requests"]
    if not groups:
        raise ValueError("No trials")
    result = {}
    for name, modes in groups.items():
        baseline = modes["off"]
        result[name] = {}
        for mode, rows in modes.items():
            if rows.keys() != baseline.keys() or any(rows[i][1] != baseline[i][1] for i in rows):
                raise ValueError("Unmatched trial")
            values = [stats for stats, _ in rows.values()]
            if any(s.keys() != values[0].keys() for s in values):
                raise ValueError("Inconsistent source availability")
            item = dict(pairs=len(values), requests=sum(n for _, n in rows.values()),
                        medians={k: median(s[k] for s in values) for k in values[0]},
                        paired_change={k: median(rows[i][0][k] / baseline[i][0][k] - 1 for i in rows)
                                       for k in ("median_ns", "p95_ns", "burst_ns")})
            if "min_coverage" in values[0]:
                item["min_coverage"] = min(s["min_coverage"] for s in values)
            if "max_gap_ns" in values[0]:
                item["max_gap_ns"] = max(s["max_gap_ns"] for s in values)
                item["bursts_with_samples"] = sum(s["bursts_with_samples"] for s in values)
            result[name][mode] = item
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(json.dumps(report(parser.parse_args().root), indent=2, allow_nan=False))
