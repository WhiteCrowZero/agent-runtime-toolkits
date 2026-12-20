"""Reconcile sealed edge archives with their plans and raw collector evidence."""
from collections import Counter
from itertools import product
import json

from agent_runtime_toolkits.archive.harness_layout import VERSION
from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.collectors.light import summarize_light
from agent_runtime_toolkits.edge.model import MAX_RETRIES
from .native import DSH_PROFILE


def read_rows(path):
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise ArchiveError(f"{path.name}:{number}: invalid JSON") from exc
            if not isinstance(row, dict):
                raise ArchiveError(f"{path.name}:{number}: expected an object")
            yield row


def indexed(path, key):
    rows = {}
    for row in read_rows(path):
        if not row[key] or row[key] in rows:
            raise ArchiveError(f"{path.name}: missing or duplicate {key}")
        rows[row[key]] = row
    return rows


def verify_samples(instance, receipts, scope, result):
    for name in ("light", "workload"):
        receipt = receipts[name]
        path = instance / "resources" / (name + ".jsonl")
        actual = summarize_light(path, receipt["window_start_ns"], receipt["window_end_ns"],
                                 result["interval_ms"])
        if (not actual["samples"] or actual["scope_identity"][0] != scope
                or receipt["scope"] != scope or receipt["written_bytes"] != path.stat().st_size
                or any(receipt[k] != v for k, v in actual.items())):
            raise ArchiveError(f"{name} samples disagree with collector receipt")
    if result["profile"] == "standard":
        for name in ("host", "workload_host", "system"):
            if not receipts[name]["measured"]:
                raise ArchiveError(f"Missing {name} observations")


def verify_requests(requests, model, contexts, events):
    if not requests or len(requests) != len(model) or len(contexts) != len(model):
        raise ArchiveError("Request count differs from trace")
    by_request = {}
    turn = attempt = 1
    for raw, request in zip(requests, model, strict=True):
        key = f"{turn}-{attempt}"
        if (raw["stream"] is not True or request["streaming"] is not True or attempt > MAX_RETRIES + 1
                or raw["attempt"] != attempt or request["attempt"] != attempt or raw["turn"] != turn
                or request["turn_id"] != turn or request["request_id"] != key):
            raise ArchiveError("Stream or attempt mismatch")
        event = events[request["event_id"]]
        status = "ok" if raw.get("ok") else "error"
        if (event["status"] != status or event["phase"] != "model_request"
                or event["request_id"] != key or event["origin_t"]["start_ns"] != raw["start_ns"]
                or event["origin_t"]["end_ns"] != raw["end_ns"]):
            raise ArchiveError("Request status or interval mismatch")
        for field in ("first_content_ns", "last_content_ns"):
            if raw.get(field) is not None and request[field] != raw[field] - raw["start_ns"]:
                raise ArchiveError("Unexpected streaming delay")
        by_request[key] = raw
        if status == "ok":
            if (not raw["chunks"] or not raw["finish_reason"]
                    or not raw["start_ns"] <= raw["first_content_ns"] <= raw["last_content_ns"] <= raw["end_ns"]):
                raise ArchiveError("Incomplete streaming evidence")
            turn, attempt = turn + 1, 1
        else:
            attempt += 1
    if attempt != 1:
        raise ArchiveError("Last request failed")
    if {c["request_id"] for c in contexts.values()} != set(by_request):
        raise ArchiveError("Missing request context")
    for ctx in contexts.values():
        raw = by_request[ctx["request_id"]]
        if (ctx["turn_id"] != raw["turn"] or ctx["context_bytes"] != raw["context_bytes"]
                or ctx["tool_definition_bytes"] != raw["tools_bytes"]):
            raise ArchiveError("Context differs from raw request")
    return by_request


def verify_tool(call, tool, contexts, requests, events, snapshots, delegated):
    event = events[call["event_id"]]
    if (event["status"] != "ok" or event["phase"] != "tool_execute" or not tool["ok"]
            or tool["turn"] != call["turn_id"] or tool["action"] != call["tool"]
            or event["origin_t"]["start_ns"] != tool["start_ns"] or event["origin_t"]["end_ns"] != tool["end_ns"]
            or not requests[call["request_id"]].get("ok")
            or tool["observation_bytes"] != call["observation_bytes"]):
        raise ArchiveError("Tool execution mismatch")
    context = contexts[call["next_context_event_id"]]
    feedback = requests[context["request_id"]]
    if (tool["id"] not in feedback["feedback"] or feedback["turn"] <= tool["turn"]
            or feedback["start_ns"] < tool["received_ns"] or not call["next_context_bytes"]
            or [call["tool_call_id"], call["next_context_bytes"]] not in context["tool_inputs"]):
        raise ArchiveError("Unlinked tool response")
    for side in ("before", "after"):
        row = snapshots[call[side + "_snapshot_id"]]
        point_time = row["snapshot"]["t_mono_ns"]
        if (row["boundary"] != side or row["tool_event_id"] != call["event_id"]
                or row["tool_call_id"] != call["tool_call_id"] or row["request_id"] != call["request_id"]
                or (side == "before" and not tool["dispatch_ns"] <= point_time <= tool["start_ns"])
                or (side == "after" and not tool["received_ns"] <= point_time <= feedback["start_ns"])):
            raise ArchiveError("Wrong tool snapshot boundary")
        for role in ("harness", "workload"):
            point = row["snapshot"][role]
            if delegated:
                if point["memory.current"] < 0 or point["cpu.stat"]["usage_usec"] < 0:
                    raise ArchiveError("Invalid group counters")
            elif point["rss_bytes"] < 0 or point["cpu_us"] < 0:
                raise ArchiveError("Invalid process counters")


def case_summary(archive):
    archive.verify()
    inspected = archive.inspect()
    if inspected["manifest"].get("harness_layout_version") != VERSION:
        raise ArchiveError("Expected current Edge layout")
    result = inspected["result"]
    if not result["ok"] or result["collection_status"] != "complete":
        raise ArchiveError(result.get("error", "Incomplete collection"))
    root = archive.path
    config = json.loads((root / "config.resolved.json").read_bytes())
    if result["harness"] == "dsh" and (config["dsh_profile"] != DSH_PROFILE or result["dsh_profile"] != DSH_PROFILE):
        raise ArchiveError("Unexpected DSH profile")
    if (result["reference"] != archive.reference or result["compaction_enabled"] is not True
            or result["retries"] != MAX_RETRIES or result["interval_ms"] != config["collection_interval_ms"]
            or any(config[k] != result[k] for k in ("harness", "workload", "index", "scope", "mode", "profile",
                                                    "model", "compaction_enabled", "retries", "budget_usd", "timeout_s"))):
        raise ArchiveError("Inconsistent run configuration")
    instance = root / "instances" / result["harness"]
    coverage = result["coverage"]
    receipts = indexed(root / "collector.jsonl", "source")
    groups = [coverage[name + "_resources"] for name in ("harness", "workload")]
    scope = groups[0]["scope"]
    delegated = scope == "cgroup_v2"
    if scope not in ("cgroup_v2", "root_pid") or scope != groups[1]["scope"]:
        raise ArchiveError("Mismatched resource scopes")
    if delegated and (not all(g["verified"] for g in groups) or groups[0]["path"] == groups[1]["path"]):
        raise ArchiveError("Unverified or shared resource group")
    verify_samples(instance, receipts, scope, result)
    requests = list(read_rows(root / "requests.jsonl"))
    trace = instance / "trace"
    events = indexed(trace / "events.jsonl", "event_id")
    if any(r["status"] == "incomplete" or r["duration_ns"] is None for r in events.values()):
        raise ArchiveError("Incomplete trace interval")
    contexts = indexed(trace / "context-snapshots.jsonl", "event_id")
    model = list(read_rows(trace / "model-requests.jsonl"))
    by_request = verify_requests(requests, model, contexts, events)
    calls = indexed(trace / "tool-calls.jsonl", "invocation_id")
    tools = indexed(root / "tools.jsonl", "id")
    snapshots = indexed(instance / "resources/tool-snapshots.jsonl", "snapshot_id")
    counts = coverage["trace"]
    if (not calls or calls.keys() != tools.keys() or len(snapshots) != len(calls) * 2
            or any(n != len(calls) for n in (result["feedback"], result["calls"], counts["tool_snapshot_pairs"],
                                              counts["context_memory"]["linked_executions"]))):
        raise ArchiveError("Missing tool evidence")
    for identifier, call in calls.items():
        verify_tool(call, tools[identifier], contexts, by_request, events, snapshots, delegated)
    if result["profile"] == "standard" and not (counts["host_full_memory_observations"] and
                                                counts["workload_full_memory_observations"]):
        raise ArchiveError("No PSS/USS observations")
    return dict(reference=archive.reference, harness=result["harness"], workload=result["workload"],
                task=result["index"], profile=result["profile"], mode=result["mode"], model=result["model"],
                wall_ns=result["end_ns"] - result["start_ns"], estimated_usd=result["estimated_usd"],
                requests=len(model), retries=sum(r["attempt"] > 1 for r in requests),
                calls=len(calls), snapshot_pairs=counts["tool_snapshot_pairs"],
                context_links=counts["context_memory"]["linked_executions"],
                harness_full_memory_observations=counts["host_full_memory_observations"], scope=scope,
                workload_full_memory_observations=counts["workload_full_memory_observations"],
                harness_samples=receipts["light"]["samples"], workload_samples=receipts["workload"]["samples"],
                sampled_memory_metric="memory.current" if delegated else "root_pid_rss",
                harness_sampled_peak_bytes=receipts["light"]["sampled_peak_bytes"],
                workload_sampled_peak_bytes=receipts["workload"]["sampled_peak_bytes"],
                kernel_peaks_bytes={g["role"]: g.get("end", {}).get("memory.peak") for g in groups},
                min_coverage=min(r["coverage"] for r in receipts.values()),
                sampler_cpu_ns=sum(r["collector_cpu_ns"] for r in receipts.values()),
                sampling_bytes=sum(r["written_bytes"] for r in receipts.values()),
                first_content_delays_ns=[r["first_content_ns"] - r["start_ns"] for r in requests if r.get("ok")])


def check(paths, require_grid=False, *, require_all=False, require_cgroup=False):
    results, errors = [], []
    invalid = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError)
    for path in paths:
        seen = set()
        try:
            plan = json.loads((path / "plan.json").read_bytes())
            if plan.get("layout_version") != VERSION:
                raise ArchiveError(f"Expected Edge plan layout v{VERSION}")
            expected = plan["cases"]
            if not isinstance(expected, dict) or not expected:
                raise ArchiveError("Missing matrix plan")
            for item in read_rows(path / "batch.jsonl"):
                case = item.get("case")
                try:
                    if not isinstance(case, str) or case not in expected or case in seen:
                        raise ArchiveError("Unexpected or duplicate case")
                    seen.add(case)
                    archive = RunArchive.open(path, item["reference"])
                    row = case_summary(archive)
                    if (case != archive.experiment_id or plan["profile"] != row["profile"]
                            or any(plan[k] != row[k] for k in ("model", "scope", "mode"))
                            or expected[case] != [row["harness"], row["workload"], row["task"]]
                            or any(item[k] != row[k] for k in ("harness", "workload", "profile", "mode", "model", "scope"))
                            or item["index"] != row["task"] or not item["ok"]):
                        raise ArchiveError("Batch entry mismatch")
                    if require_cgroup and row["scope"] != "cgroup_v2":
                        raise ArchiveError("Separate cgroup v2 scopes required")
                    results.append(dict(path=str(path), **row))
                except invalid as exc:
                    errors.append(dict(path=str(path), case=case, reason=str(exc)))
            if missing := expected.keys() - seen:
                errors.append(dict(path=str(path), missing_cases=sorted(missing)))
        except invalid as exc:
            errors.append(dict(path=str(path), reason=str(exc)))
    keys = ("harness", "workload", "task", "profile", "mode", "model", "scope")
    axes = {k: sorted({r[k] for r in results}) for k in keys}
    if require_grid or require_all:
        if require_all:
            from .runner import HARNESSES, WORKLOADS
            if set(axes["harness"]) - set(HARNESSES) or set(axes["workload"]) - set(WORKLOADS):
                errors.append(dict(reason="Unregistered matrix entries"))
            axes.update(harness=sorted(HARNESSES), workload=sorted(WORKLOADS))
        cells = Counter(tuple(r[k] for k in keys) for r in results)
        if repeated := [key for key, count in cells.items() if count > 1]:
            errors.append(dict(duplicate_cells=sorted(repeated)))
        if missing := set(product(*axes.values())) - cells.keys():
            errors.append(dict(missing_cells=sorted(missing)))
    totals = {k: sum(r[k] for r in results) for k in ("requests", "retries", "calls", "snapshot_pairs",
              "context_links", "harness_full_memory_observations", "workload_full_memory_observations", "harness_samples", "workload_samples",
              "sampler_cpu_ns", "sampling_bytes")}
    return dict(ok=bool(results) and not errors, verified=len(results), errors=errors, axes=axes,
                scopes=dict(Counter(r["scope"] for r in results)), totals=totals,
                min_coverage=min((r["min_coverage"] for r in results), default=None), cases=results)
