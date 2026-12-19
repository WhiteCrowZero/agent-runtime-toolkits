"""Join native tool spans offline. Never infer backend time from wall time."""
from collections import Counter, defaultdict

INVENTORY = {"tool_discover", "tool_register", "tool_load", "tool_expose"}
STAGES = ("tool_parse", "tool_validate", "tool_queue", "tool_dispatch", "tool_execute",
          "tool_transport", "tool_backend", "tool_format", "tool_store", "tool_skipped")
DETAILS = ("tool", "backend", "argument_bytes", "combined_output_bytes", "observation_bytes",
           "truncated", "elided_bytes", "returncode", "worker_reused", "cache_hit",
           "before_wait_ns", "after_wait_ns", "parent_invocation_id")


def elapsed(row):
    start, end = row.get("start_mono_ns"), row.get("end_mono_ns")
    if start is None or end is None or end < start or row.get("status") == "interrupted":
        return None
    return end - start


def union(rows):
    if not rows or any(elapsed(row) is None for row in rows):
        return None
    total, last = 0, None
    for row in sorted(rows, key=lambda r: r["start_mono_ns"]):
        start, end = row["start_mono_ns"], row["end_mono_ns"]
        if last is None:
            last = start
        total += max(0, end - max(start, last))
        last = max(last, end)
    return total


def tool_pipeline(events, memory, calls=()):
    """An invocation is one attempt. Model tool_call_id is not a unique invocation ID."""
    inventory, groups = [], defaultdict(list)
    orphaned = 0
    detail = {call["event_id"]: call for call in calls}
    owners = defaultdict(list)
    for call in calls:
        for key in ("dispatch_event_id", "observation_event_id"):
            if call.get(key):
                owners[call[key]].append(call["event_id"])
    events = sorted(events, key=lambda e: e.get("start_mono_ns") or 0)
    docker = {e["event_id"]: e for e in events if e["phase"] == "docker_exec"}
    for event in events:
        phase = event["phase"]
        if phase in INVENTORY:
            inventory.append(dict(phase=phase, event_id=event.get("event_id"), tool=event.get("tool"),
                                  count=event.get("tool_count"), definition_bytes=event.get("tool_definition_bytes"),
                                  duration_ns=elapsed(event), status=event.get("status"),
                                  memory=memory.window(event["start_mono_ns"], event.get("end_mono_ns"))))
            continue
        if phase not in STAGES and phase != "format_observations":
            continue
        key = event.get("event_id")
        row = {**event, **detail.get(key, {})}
        invocation = row.get("invocation_id")
        if invocation is None and phase == "tool_execute":
            invocation = key
        if invocation is None and len(owners[key]) == 1:
            owner = owners[key][0]
            invocation = detail[owner].get("invocation_id", owner)
        if invocation is None:
            orphaned += 1
            continue
        if phase == "format_observations":
            row["phase"] = "tool_format"
        groups[invocation].append(row)

    results, used = [], set()
    for invocation, rows in groups.items():
        by_stage = defaultdict(list)
        for row in rows:
            by_stage[row["phase"]].append(row)
        executions = by_stage["tool_execute"]
        if len(executions) > 1:
            raise ValueError("Duplicate tool invocation ID")
        main = executions[0] if executions else rows[0]
        durations = {k: union(by_stage[k]) for k in STAGES}
        record = dict(invocation_id=invocation, event_id=main.get("event_id"), tool_call_id=main.get("tool_call_id"),
                      session_id=main.get("session_id"), episode_id=main.get("episode_id"),
                      stage_ns=durations, executed=bool(executions), status=main.get("status"),
                      stages=[{"phase": r["phase"], "event_id": r.get("event_id"), "status": r.get("status"),
                               "duration_ns": elapsed(r)} for r in rows])
        for field in DETAILS:
            values = [r[field] for r in rows if r.get(field) is not None]
            if values:
                record[field] = values[-1]
        ids = [main["docker_exec_id"]] if main.get("docker_exec_id") else main.get("docker_exec_ids", [])
        if ids:
            record.setdefault("backend", "docker_exec")
            record["docker_exec_ids"] = ids
            record["mapped_exec_ns"] = union([docker[i] for i in ids]) if all(i in docker for i in ids) else None
        if executions and len(by_stage["tool_dispatch"]) == 1:
            dispatch = by_stage["tool_dispatch"][0]
            if (elapsed(main) is not None and elapsed(dispatch) is not None
                    and dispatch["start_mono_ns"] <= main["start_mono_ns"]
                    and dispatch["end_mono_ns"] >= main["end_mono_ns"]):
                record["dispatch_before_ns"] = main["start_mono_ns"] - dispatch["start_mono_ns"]
                record["dispatch_after_ns"] = dispatch["end_mono_ns"] - main["end_mono_ns"]
        if executions:
            name = record.get("tool")
            if name:
                record["first_observed"] = name not in used
                used.add(name)
            record["memory"] = memory.window(main["start_mono_ns"], main.get("end_mono_ns"))
        results.append(record)
    return dict(inventory=inventory, invocations=results, distinct_executed_tools=len(used),
                memory_metric=memory.metric, unlinked_spans=orphaned,
                stage_coverage=dict(Counter(k for r in results for k, v in r["stage_ns"].items() if v is not None)))
