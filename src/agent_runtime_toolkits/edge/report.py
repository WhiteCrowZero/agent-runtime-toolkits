"""Check sealed matrix evidence rather than counting successful process exits."""
from collections import Counter
from itertools import product
import json

from agent_runtime_toolkits.archive.store import RunArchive, ArchiveError


def read_rows(path):
    with path.open("rb") as stream:
        for line in stream:
            yield json.loads(line)


def case_summary(archive):
    archive.verify()
    result = archive.inspect()["result"]
    if not result["ok"] or result["collection_status"] != "complete":
        raise ArchiveError(result.get("error", "Incomplete collection"))
    root = archive.path
    instance = root / "instances" / result["harness"]
    coverage = result["coverage"]
    receipts = {r["source"]: r for r in read_rows(root / "collector.jsonl")}
    groups = [coverage[name + "_resources"] for name in ("harness", "workload")]
    delegated = groups[0]["scope"] == "cgroup_v2"
    if not all(g["scope"] == groups[0]["scope"] for g in groups):
        raise ArchiveError("Mismatched resource scopes")
    if delegated and (not all(g["verified"] for g in groups) or groups[0]["path"] == groups[1]["path"]):
        raise ArchiveError("Unverified or shared resource group")
    requests = list(read_rows(root / "requests.jsonl"))
    trace = instance / "trace"
    events = {r["event_id"]: r for r in read_rows(trace / "events.jsonl")}
    if any(r["status"] == "incomplete" or r["duration_ns"] is None for r in events.values()):
        raise ArchiveError("Incomplete trace interval")
    calls = list(read_rows(trace / "tool-calls.jsonl"))
    links = {c["event_id"] for c in read_rows(trace / "context-snapshots.jsonl")}
    model = list(read_rows(trace / "model-requests.jsonl"))
    snapshots = {s["snapshot_id"]: s["snapshot"]
                 for s in read_rows(instance / "resources/tool-snapshots.jsonl")}
    if not requests or len(requests) != len(model) or len(links) != len(model):
        raise ArchiveError("Request count differs from trace")
    for raw, request in zip(requests, model, strict=True):
        status = "ok" if raw.get("ok") else "error"
        if events[request["event_id"]]["status"] != status:
            raise ArchiveError("Request status mismatch")
        for field in ("first_content_ns", "last_content_ns"):
            if raw.get(field) and request[field] != raw[field] - raw["start_ns"]:
                raise ArchiveError("Unexpected streaming delay")
        if (not raw["stream"] or not request["streaming"] or not 1 <= raw["attempt"] <= 4
                or raw["attempt"] != request["attempt"] or raw["turn"] != request["turn_id"]):
            raise ArchiveError("Stream or attempt mismatch")
    if not calls or len(calls) != result["feedback"] or len(calls) != result["calls"]:
        raise ArchiveError("Missing tool evidence")
    for call in calls:
        if events[call["event_id"]]["status"] != "ok":
            raise ArchiveError("Unsuccessful tool execution")
        if call["next_context_event_id"] not in links or call["next_context_bytes"] is None:
            raise ArchiveError("Unlinked tool response")
        for side in ("before", "after"):
            snapshot = snapshots[call[side + "_snapshot_id"]]
            for role in ("harness", "workload"):
                point = snapshot[role]
                if delegated:
                    if point["memory.current"] < 0 or point["cpu.stat"]["usage_usec"] < 0:
                        raise ArchiveError("Invalid group counters")
                elif point["rss_bytes"] < 0 or point["cpu_us"] < 0:
                    raise ArchiveError("Invalid process counters")
    counts = coverage["trace"]
    if result["profile"] == "standard" and not counts["host_full_memory_observations"]:
        raise ArchiveError("No PSS/USS observations")
    return dict(reference=archive.reference, harness=result["harness"], workload=result["workload"],
                task=result["index"], profile=result["profile"], mode=result["mode"],
                requests=len(model), calls=len(calls), snapshot_pairs=counts["tool_snapshot_pairs"],
                context_links=counts["context_memory"]["linked_executions"],
                full_memory_observations=counts["host_full_memory_observations"],
                scope=groups[0]["scope"],
                harness_sampled_peak_bytes=receipts["light"]["sampled_peak_bytes"],
                workload_sampled_peak_bytes=receipts["workload"]["sampled_peak_bytes"],
                kernel_peaks_bytes=[g.get("end", {}).get("memory.peak") for g in groups],
                min_coverage=min(r["coverage"] for r in receipts.values()),
                sampler_cpu_ns=sum(r["collector_cpu_ns"] for r in receipts.values()),
                sampling_bytes=sum(r["written_bytes"] for r in receipts.values()),
                first_content_delays_ns=[r["first_content_ns"] - r["start_ns"] for r in requests if r.get("ok")])


def check(paths, require_grid=False):
    results, errors = [], []
    for path in paths:
        seen = set()
        for item in read_rows(path / "batch.jsonl"):
            try:
                archive = RunArchive.open(path, item["reference"])
                row = case_summary(archive)
                if (item["case"] != archive.experiment_id or item["case"] in seen
                        or any(item[k] != row[k] for k in ("harness", "workload", "profile", "mode"))
                        or item["index"] != row["task"] or not item["ok"]):
                    raise ArchiveError("Batch entry mismatch")
                results.append(row)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                errors.append(dict(path=str(path), case=item["case"], reason=str(exc)))
            seen.add(item["case"])
        plan = path / "plan.json"
        if plan.exists():
            expected = set(json.loads(plan.read_bytes())["cases"])
            if expected != seen:
                errors.append(dict(path=str(path), unexpected_or_missing=sorted(expected ^ seen)))
    keys = ("harness", "workload", "task", "profile", "mode")
    if require_grid:
        cells = {tuple(r[k] for k in keys) for r in results}
        missing = set(product(*({r[k] for r in results} for k in keys))) - cells
        if missing:
            errors.append(dict(missing_cells=sorted(missing)))
    totals = {k: sum(r[k] for r in results) for k in ("requests", "calls", "snapshot_pairs", "context_links",
              "full_memory_observations", "sampler_cpu_ns", "sampling_bytes")}
    return dict(ok=bool(results) and not errors, verified=len(results), errors=errors,
                scopes=dict(Counter(r["scope"] for r in results)), totals=totals,
                min_coverage=min((r["min_coverage"] for r in results), default=None), cases=results)
