"""Join external observation and optional plugin intervals for a single Harness process."""

import base64
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import re

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.attribution import annotate_memory, link_contexts, memory_windows
from agent_runtime_toolkits.collectors.context_links import context_report
from agent_runtime_toolkits.collectors.tools import tool_pipeline
from agent_runtime_toolkits.collectors.lifecycle import MemorySeries, lifecycle
from agent_runtime_toolkits.collectors.quality import trace_quality
from agent_runtime_toolkits.replay.steps import eligibility


def _read_spans(path: Path, secret: str | tuple, issues: list) -> list[dict]:
    rows = {}
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                item = json.loads(line)
                key = item["event_id"]
                if "start_ns" in item:
                    rows[key] = {**item, "end_ns": None, "status": "incomplete"}
                else:
                    rows[key].update(item)
            except (KeyError, TypeError, ValueError):
                issues.append("invalid_boundary")
    # Redact after decoding, including JSON-escaped secrets.
    secrets = [s for s in (secret if isinstance(secret, tuple) else (secret,)) if s]
    def clean(value, key=None):
        if isinstance(value, str):
            if key == "stdin_b64":
                try:
                    decoded = base64.b64decode(value, validate=True)
                except ValueError:
                    return "[REDACTED]"
                return "[REDACTED]" if any(s.encode() in decoded for s in secrets) else value
            for s in secrets:
                value = value.replace(s, "[REDACTED]")
            return value
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {(clean(k) if key == "env" else k): clean(v, k) for k, v in value.items()}
        return value
    return [clean(row) for row in rows.values()]


def _host_coverage(path: Path, issues: list[str]) -> dict:
    samples = processes = full = skipped = 0
    if path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    records = row["processes"]
                    complete = sum(all(p.get(k) is not None for k in (
                        "pss_bytes", "uss_bytes", "rss_anon_bytes", "rss_file_bytes", "swap_bytes",
                    )) for p in records)
                    skipped += row["skipped_processes"]
                    samples += 1
                    processes += len(records)
                    full += complete
                except (ValueError, KeyError, TypeError, AttributeError):
                    issues.append("invalid_host_record")
    return {"host_sample_count": samples, "host_process_observations": processes,
            "host_full_memory_observations": full, "host_skipped_processes": skipped}


def interval_union(events):
    ranges = sorted((e["start_mono_ns"], e["end_mono_ns"]) for e in events if e["duration_ns"] is not None)
    total = 0
    right = None
    for start, end in ranges:
        left = start if right is None else max(start, right)
        total += max(0, end-left)
        right = max(left, end)
    return total if ranges else None


_PHASES = {"parse_actions": "response_parsing", "format_observations": "result_processing",
           "context_prepare": "context", "context_measure": "context", "model_request": "model_wait",
           "tool_dispatch": "dispatch", "tool_execute": "tool_execution"}


def _normalize(row: dict, anchor: dict, utc_ns: int) -> dict:
    external = row["source"] == "docker_events"
    start = row.pop("start_utc_ns" if external else "start_ns")
    end = row.pop("end_utc_ns" if external else "end_ns")
    offset = utc_ns if external else anchor["t_mono_ns"]
    duration = end - start if start is not None and end is not None and end >= start else None
    return {
        **row, "common_phase": _PHASES.get(row.get("phase"), row.get("phase")),
        "clock_mapping_error_ns": None if external else 0, "kind": "interval", "parent_event_id": row.get("parent_event_id"), "turn_id": row.get("turn_id"),
        "request_id": row.get("request_id"), "tool_call_id": row.get("tool_call_id"),
        "origin_t": {"clock": "daemon_utc" if external else "host_monotonic", "start_ns": start, "end_ns": end},
        "timing_quality": "utc_mapped" if external else "monotonic",
        "t_mono_ns": (start if start is not None else end) - offset,
        "start_mono_ns": start - offset if start is not None else None,
        "end_mono_ns": end - offset if end is not None else None, "duration_ns": duration,
    }


def _inside(inner, outer):
    return (inner["duration_ns"] is not None and outer["duration_ns"] is not None and
            outer["start_mono_ns"] <= inner["start_mono_ns"] <= inner["end_mono_ns"] <= outer["end_mono_ns"])


def _snapshot_id(control, name):
    if isinstance(name, str) and re.fullmatch(r"[0-9a-f]{32}\.json", name):
        path = control / "tool-snapshots" / name
        if path.is_file():
            return path.stem
    return None


_INTERVAL_FIELDS = {
    "process_rss_start_bytes", "process_rss_end_bytes",
    "process_delta", "common_phase", "clock_mapping_error_ns", "kind", "phase", "source", "parent_event_id", "status", "error_type", "origin_t", "timing_quality",
    "t_mono_ns", "start_mono_ns", "end_mono_ns", "duration_ns",
}
_JOIN_KEYS = {"event_id", "turn_id", "request_id", "tool_call_id"}


def _take_details(event):
    """Move measurements to their detail stream. Keep only interval metadata and join keys."""
    detail = {key: event[key] for key in ("event_id", "turn_id", "request_id")}
    if event["phase"] == "tool_execute":
        detail["tool_call_id"] = event["tool_call_id"]
    for key in list(event):
        if key in _INTERVAL_FIELDS or key in _JOIN_KEYS:
            continue
        detail[key] = event.pop(key)
    return detail


def _tool_rows(groups, control):
    """Keep each actual invocation separate, including repeated IDs and missing results."""
    observations = defaultdict(list)
    for row in groups["format_observations"]:
        for item in row.pop("observations", []):
            observations[row["turn_id"], item["tool_call_id"]].append((item, row))
    for row in groups["tool_dispatch"] + groups["tool_execute"]:
        for side in ("before", "after"):
            if side in row:
                row[f"{side}_snapshot_id"] = _snapshot_id(control, row.pop(side))
    dispatches = {row["event_id"]: row for row in groups["tool_dispatch"]}
    calls = []
    for event in groups["tool_execute"]:
        call = _take_details(event)
        dispatch = dispatches.get(event["parent_event_id"], {})
        if dispatch:
            call["dispatch_event_id"] = dispatch["event_id"]
            # A killed dispatch may only have recorded its before ID on the child.
            for key in ("before_snapshot_id", "after_snapshot_id", "before_wait_ns", "after_wait_ns"):
                if key in dispatch:
                    call[key] = dispatch.pop(key)
            dispatch.pop("tool", None)
        call.setdefault("before_snapshot_id", None)
        call.setdefault("after_snapshot_id", None)
        key = (event["turn_id"], event["tool_call_id"])
        if observations[key]:
            item, formatted = observations[key].pop(0)
            call.update(item, observation_event_id=formatted["event_id"])
        # A Pi edit can read and write in separate execs. Require the adapter's
        # exact count and exclusive containment before associating any of them.
        if call.get("backend") == "workload_process":
            calls.append(call)
            continue
        matches = [exe for exe in groups["docker_exec"] if _inside(exe, event)]
        if len(matches) == call.get("docker_exec_expected", 1) and all(
            sum(_inside(exe, tool) for tool in groups["tool_execute"]) == 1 for exe in matches
        ):
            for execution in matches:
                execution.update(parent_event_id=event["event_id"], tool_call_id=event["tool_call_id"],
                                 turn_id=event["turn_id"], request_id=event["request_id"])
            if len(matches) == 1:
                call.update(docker_exec_id=matches[0]["event_id"], docker_match="unique_time_window")
            else:
                call.update(docker_exec_ids=[exe["event_id"] for exe in matches], docker_match="counted_time_window")
        calls.append(call)
    for remaining in observations.values():
        for item, formatted in remaining:
            formatted.setdefault("unmatched_observations", []).append(item)
    return calls


def _link_samples(calls, events, path: Path, utc_ns: int, issues: list[str], task_pid: int | None):
    """Link to raw line numbers by UTC without treating a sampled PID as a tool identity."""
    if not calls or not path.is_file():
        return
    times = []
    lines = []
    extra_process = []
    with path.open(encoding="utf-8", errors="replace") as stream:
        for index, line in enumerate(stream, 1):
            try:
                sample = json.loads(line)
                stamp = sample["t_utc_ns"] - utc_ns
                if times and stamp < times[-1]:
                    issues.append("container_clock_regression")
                    return
                if sample.get("sample_kind") == "core":
                    members = sample["files"]["cgroup.procs"]
                    extra = (any(int(pid) != task_pid for pid in members["text"].split())
                             if members["availability"] == "ok" else None)
                else:
                    extra = any(p["pid"] != task_pid for p in sample["processes"])
                extra_process.append(extra)
                times.append(stamp)
                lines.append(index)
            except (TypeError, KeyError, ValueError):
                issues.append("invalid_periodic_record")
    for call, event in zip(calls, events, strict=True):
        if event["duration_ns"] is None:
            continue
        lo = bisect_left(times, event["start_mono_ns"])
        hi = bisect_right(times, event["end_mono_ns"])
        call.update(periodic_sample_lines=lines[lo:hi], sample_alignment="utc_mapped",
                    samples_with_extra_process=(sum(extra_process[lo:hi])
                                                if task_pid is not None and None not in extra_process[lo:hi] else None))


def collect_trace(archive: RunArchive, instance: str, runtime: Path, secret: str | tuple,
                  executions: list[dict], issues: list[str], task_pid: int | None = None, *,
                  finished_ns: int | None = None, execution: str | None = None) -> dict:
    """Seal redacted, run-relative event streams. Raw resource snapshots stay independent."""
    anchor = archive.inspect()["manifest"]["clock_anchor"]
    utc = datetime.fromisoformat(anchor["utc"])
    utc_ns = int(utc.timestamp()) * 10**9 + utc.microsecond * 1000
    prefix = f"instances/{instance}"
    control = archive.path / prefix / "control"
    rows = _read_spans(runtime / "runner.jsonl", secret, issues)
    rows += _read_spans(runtime / "observer.jsonl", secret, issues)
    # The runner knows when local observation stopped, not when remote inference ended.
    interrupted = 0
    for row in rows:
        if (row["phase"] in ("model_turn", "model_request") and row["end_ns"] is None
                and finished_ns is not None and finished_ns >= row["start_ns"]
                and execution in ("timeout", "cancelled", "oom_killed", "exited_error")):
            row.update(status="interrupted", error_type=execution, end_ns=finished_ns)
            if row["phase"] == "model_request":
                interrupted += 1
                row["stop_reason"] = execution
    events = [_normalize(row, anchor, utc_ns) for row in rows + executions]
    for event in events:
        if event["status"] == "interrupted":
            event.update(timing_quality="runner_cutoff", duration_ns=None)
            event["origin_t"]["end_ns"] = None
    events.sort(key=lambda row: row["t_mono_ns"])
    groups = defaultdict(list)
    for event in events:
        groups[event["phase"]].append(event)
    requests = [_take_details(row) for row in groups["model_request"]]
    for request in requests:
        request.setdefault("first_content_ns", None)
        request.setdefault("first_content_event", None)
        if request["first_content_ns"] is None:
            reason = "no_content_delta" if request.get("streaming") else "non_streaming"
            if request.get("stop_reason") in ("timeout", "cancelled", "oom_killed", "exited_error"):
                reason = "interrupted_before_observed_content"
            request.setdefault("first_content_ns_reason", reason)
        if request.get("usage_semantics") == "sdk_normalized":
            # Pi fills missing provider counts with zero. Keep its actual ledger in the native session.
            for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens",
                        "cache_write_tokens", "reasoning_tokens"):
                if request.get(key) == 0:
                    request[key] = None
                    request[key + "_reason"] = "sdk_zero_or_missing"
        request.setdefault("usage_source", "sdk_response" if request.get("prompt_tokens") is not None else None)
        request.setdefault("cache_source", "prompt_tokens_details" if request.get("cached_tokens") is not None else None)
    contexts = [_take_details(row) for row in groups["context_measure"]]
    for ctx in contexts:
        if ctx.get("trajectory_bytes_at_request") is None:
            ctx.setdefault("trajectory_bytes_at_request_reason", "not_written" if "trajectory_bytes_at_request" in ctx else "not_reported")
    calls = _tool_rows(groups, control)
    docker = {e["event_id"]: e for e in groups["docker_exec"]}
    for call in calls:
        keys = [call["docker_exec_id"]] if "docker_exec_id" in call else call.get("docker_exec_ids", [])
        steps = call.get("exec_steps") or call.get("outputs") or []
        if keys and steps and [docker[k].get("returncode") for k in keys] != [s.get("returncode") for s in steps]:
            issues.append("docker_exit_disagreement")
    link_contexts(contexts, calls, events)
    windows = memory_windows(events)
    annotate_memory(events + windows, control / "host-samples.jsonl", anchor["t_mono_ns"])
    _link_samples(calls, groups["tool_execute"], control / "samples.raw.jsonl", utc_ns, issues, task_pid)
    series = MemorySeries()
    for path in (control.parent / "resources/light.jsonl", control / "host-samples.jsonl"):
        if path.is_file():
            try:
                series = MemorySeries.load(path, anchor["t_mono_ns"])
            except (OSError, ValueError, TypeError, KeyError):
                issues.append("invalid_lifecycle_samples")
            break
    links = context_report(events, series, contexts, calls)
    archive.write_json(f"{prefix}/trace/context-memory.json", links)
    pipeline = tool_pipeline(events, series, calls)
    archive.write_json(f"{prefix}/trace/tool-pipeline.json", pipeline)
    for name, records in (("events", events), ("tool-calls", calls),
                          ("model-requests", requests), ("context-snapshots", contexts)):
        with archive.jsonl(f"{prefix}/trace/{name}.jsonl") as append:
            for row in records:
                append({"schema_version": 1, "run_id": archive.run_id, "instance_id": instance, **row})
    proposed = Counter((r["turn_id"], key) for r in groups["parse_actions"] for key in r.get("tool_call_ids", []))
    observed = Counter((r["turn_id"], r["tool_call_id"]) for r in calls)
    memory = _host_coverage(control / "host-samples.jsonl", issues)
    if memory["host_process_observations"] and not memory["host_full_memory_observations"]:
        issues.append("host_memory_unavailable")
    if interrupted:
        issues.append("interrupted_model_request")
    if any(event["duration_ns"] is None and event["status"] != "interrupted" for event in events):
        issues.append("incomplete_interval")
    if any(not call["before_snapshot_id"] or not call["after_snapshot_id"] for call in calls):
        issues.append("missing_tool_snapshots")
    if calls and any(not e.get("parent_event_id") for e in groups["docker_exec"]):
        issues.append("unattributed_docker_exec")
    if any(call.get("backend") != "workload_process" and "docker_exec_id" not in call and "docker_exec_ids" not in call for call in calls):
        issues.append("unmatched_docker_exec")
    if any(c.get("observation_event_id") is None for c in calls):
        issues.append("missing_tool_observation")
    measured = {c["request_id"] for c in contexts if "message_count" in c}
    if any(c.get("message_count") is None for c in contexts) or {r["request_id"] for r in requests} - measured:
        issues.append("missing_context")
    return {
        **({"_tool_replay_reasons": eligibility(calls,groups["tool_execute"])} if instance != "tool-worker" else {}),
        "context_memory": {k: links[k] for k in ("memory_metric", "missing_inventories", "linked_executions")},
        "tool_pipeline": {k: v for k, v in pipeline.items() if k not in ("inventory", "invocations")},
        "memory_windows": windows,
        "lifecycle": lifecycle(events + windows, series),
        "field_quality": trace_quality(requests, contexts, calls),
        "phase_union_ns": {phase: interval_union(rows) for phase, rows in groups.items() if rows},
        "plugin_snapshot_wait_ns": (sum(c["before_wait_ns"] + c["after_wait_ns"] for c in calls)
                                    if calls and all(type(c.get(k)) is int for c in calls
                                                    for k in ("before_wait_ns", "after_wait_ns")) else None),
        **memory, "runner_phases": sorted({r["phase"] for r in events if r["source"] == "runner"}),
        "runtime_event_count": len(events), "open_intervals": sum(r["end_mono_ns"] is None for r in events),
        "interrupted_model_requests": interrupted,
        "model_turn_count": len(groups["model_turn"]), "model_request_count": len(groups["model_request"]),
        "context_snapshot_count": sum(c.get("message_count") is not None for c in contexts),
        "tool_proposed_count": proposed.total(), "tool_execution_count": len(calls),
        "tool_proposed_matched": (proposed & observed).total(),
        "tools_with_periodic_samples": sum(bool(c.get("periodic_sample_lines")) for c in calls),
        "tools_with_extra_process_sampled": sum(bool(c.get("samples_with_extra_process")) for c in calls),
        "tool_snapshot_pairs": sum(bool(c["before_snapshot_id"] and c["after_snapshot_id"]) for c in calls),
        "docker_exec_count": len(executions),
        "docker_exec_matched": sum(bool(e.get("parent_event_id")) for e in groups["docker_exec"]),
        "issues": sorted(set(issues)),
    }
