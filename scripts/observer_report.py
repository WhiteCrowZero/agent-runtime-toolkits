"""Read a single paired observer study. Never combine records from different tapes."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median, quantiles

from agent_runtime_toolkits.archive.store import RunArchive

if __package__:
    from .measure_overhead import MODES
else:
    from measure_overhead import MODES


def stats(values):
    if not values:
        return dict(n=0, median=None, iqr=None)
    iqr = None
    if len(values) > 1:
        lower, _, upper = quantiles(values, method="inclusive")
        iqr = upper - lower
    return dict(n=len(values), median=median(values), iqr=iqr)


def paired(pairs):
    return {"absolute": stats([b - a for a, b in pairs]), "relative": stats([(b - a) / a for a, b in pairs if a])}


def samples(path):
    if path.is_symlink():
        raise ValueError(f"Measurement stream is a symbolic link: {path.name}")
    if path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                yield json.loads(line)


def measurements(data, row):
    archive = RunArchive.open(data, row["reference"])
    archive.verify()
    root = archive.path
    result = archive.inspect()["result"]
    config = archive._read_json("config.resolved.json")
    receipt = archive._read_json("replay/receipt.json")
    if (
        receipt["source"] != row["recording"]
        or receipt["mode"] != "replay"
        or receipt["upstream_requests"]
        or config["harness_id"] != row["harness"]
    ):
        raise ValueError("Replay source or Harness mismatch")
    mode = config["collection_profile"], config["collection_interval_ms"], config["observe_plugin"]
    if mode != MODES.get(row["variant"]) or receipt["timing"] != "immediate":
        raise ValueError("Incorrect trial label or replay timing")
    row["resources"] = dict(task=config["resources"], harness=config["harness_cgroup"])
    group = result["coverage"]["harness_resources"]
    if config["harness_cgroup"] != group["requested"]:
        raise ValueError("Harness cgroup configuration mismatch")
    trace = result["coverage"]["trace"]
    row.update(
        execution=result["execution_status"],
        validation=result["validation_status"],
        replay=result["replay_status"],
        collection=result["collection_status"],
        issues=trace["issues"],
        errors=result["errors"],
    )
    row["success"] = (
        row["execution"] == "completed" and row["validation"] == "passed" and row["replay"] == "matched"
    )
    row["good"] = row["success"] and row["collection"] == "complete" and not row["errors"]
    if not row["good"]:
        return
    group_cpu = group_peak = None
    if config["harness_cgroup"] is not None:
        if not group["verified"] or "cleanup_errno" in group:
            raise ValueError("Unverified Harness cgroup")
        group_cpu = group["end"]["cpu.stat"]["usage_usec"] - group["start"]["cpu.stat"]["usage_usec"]
        group_peak = group["end"].get("memory.peak")
    timing = result["timing"]
    folder = root / "instances" / row["harness"] / "resources"
    host = {}
    peak = None
    for point in samples(folder / "host-samples.jsonl"):
        processes = point["processes"]
        for p in processes:
            identity = (p["pid"], p["create_time_s"])
            host[identity] = max(host.get(identity, 0), p["cpu_usec"])
        if processes and not point["skipped_processes"] and all(p.get("pss_bytes") is not None for p in processes):
            peak = max(peak or 0, sum(p["pss_bytes"] for p in processes))
    first = (
        json.loads((folder / "cgroup-start.json").read_bytes())
        if (folder / "cgroup-start.json").exists()
        else next(samples(folder / "container-samples.jsonl"))
    )
    last = json.loads((folder / "cgroup-end.json").read_bytes())

    def cpu(point):
        return int(dict(line.split() for line in point["files"]["cpu.stat"]["text"].splitlines())["usage_usec"])

    collectors = list(samples(root / "collector.jsonl"))
    row["source_coverage"] = {r["source"]: r["coverage"] for r in collectors if "coverage" in r}
    cpu_times = [r["collector_cpu_ns"] for r in collectors]
    output_sizes = [r["written_bytes"] for r in collectors if r["source"] != "docker_events"]
    row["measurements"] = dict(
        wall_ns=timing["run_wall_ns"],
        harness_group_cpu_us=group_cpu,
        harness_group_peak_bytes=group_peak,
        runner_cpu_ns=result["runner"]["cpu_through_supervision_ns"],
        released_ns=timing["end_mono_ns"] - timing["release_mono_ns"],
        host_observed_cpu_us=sum(host.values()) if host else None,
        host_sampled_pss_peak_bytes=peak,
        light_sampled_peak_bytes=next((r["sampled_peak_bytes"] for r in collectors if r["source"] == "light"), None),
        container_cpu_us=cpu(last) - cpu(first),
        container_peak_bytes=int(last["files"]["memory.peak"]["text"])
        if "text" in last["files"]["memory.peak"]
        else None,
        periodic_observer_cpu_ns=sum(cpu_times) if None not in cpu_times else None,
        reader_peak_rss_bytes=next(
            (r["collector_peak_rss_bytes"] for r in collectors if r["source"] == "container"), None
        ),
        periodic_output_bytes=sum(output_sizes) if None not in output_sizes else None,
        context_measure_ns=trace["phase_union_ns"].get("context_measure"),
        snapshot_wait_ns=trace["plugin_snapshot_wait_ns"],
    )


def report(path):
    data = path.parents[2]
    rows = list(samples(path / "journal.jsonl"))
    if len({(r["recording"], r["case"], r["harness"]) for r in rows}) != 1:
        raise ValueError("Expected one nonempty study")
    if len({r["reference"] for r in rows}) != len(rows):
        raise ValueError("Duplicate archive")
    groups = defaultdict(dict)
    for row in rows:
        measurements(data, row)
        if row["resources"] != rows[0]["resources"]:
            raise ValueError("Inconsistent resource budgets")
        if type(row["pair"]) is not int or row["pair"] < 0 or row["warmup"] != (row["pair"] == 0):
            raise ValueError("Invalid pair or warmup")
        if row["warmup"]:
            continue
        bucket = groups[row["variant"]]
        if row["pair"] in bucket:
            raise ValueError("Duplicate pair")
        bucket[row["pair"]] = row

    def compare(name, baseline, key):
        pairs = []
        for n, current in groups[name].items():
            other = groups.get(baseline, {}).get(n)
            if current["good"] and other and other["good"]:
                a, b = other["measurements"][key], current["measurements"][key]
                if a is not None and b is not None:
                    pairs.append((a, b))
        return paired(pairs)

    summary = {}
    for name, bucket in groups.items():
        valid = [r for r in bucket.values() if r["good"]]
        keys = sorted({key for r in valid for key in r["measurements"]})
        changes = {key: compare(name, "off", key) for key in keys}
        ratio = changes.get("wall_ns", {}).get("relative", {})
        summary[name] = dict(
            attempted=len(bucket),
            successful=sum(r["success"] for r in bucket.values()),
            valid=len(valid),
            against_off=changes,
            median_and_iqr={
                key: stats([r["measurements"][key] for r in valid if r["measurements"][key] is not None])
                for key in keys
            },
            candidate=(
                name in ("standard200", "standard500")
                and ratio.get("n", 0) >= 5
                and ratio["n"] == len(bucket) == len(groups["off"])
                and ratio["median"] <= 0.10
            ),
        )
    if "standard200" in groups and "no_plugin" in groups:
        summary["standard200"]["against_no_plugin"] = compare("standard200", "no_plugin", "wall_ns")
    return dict(summary=summary, trials=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("study", type=Path)
    document = report(parser.parse_args().study.resolve())
    print(json.dumps(document, indent=2, allow_nan=False))
