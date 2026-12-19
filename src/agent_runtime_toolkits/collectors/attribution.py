"""Join process and context observations by measured intervals and explicit identifiers."""

import json
from bisect import bisect_left, bisect_right
from collections import Counter

from .context_links import scope


def memory_windows(events):
    """Derived windows have no invented boundary events or extra CPU attribution."""
    points = {e["phase"]: e["end_mono_ns"] for e in events if e["source"] == "runner"}
    windows = []

    def add(name, start, end, **keys):
        if start is not None and end is not None and start <= end:
            windows.append(
                dict(
                    phase=name,
                    start_mono_ns=start,
                    end_mono_ns=end,
                    duration_ns=end - start,
                    source="derived",
                    **keys,
                )
            )

    release = points.get("release")
    finish = points.get("harness")
    add("launch_to_release", points.get("launch"), release)
    add("released", release, finish)
    requests = [e for e in events if e["phase"] == "model_request"]
    if requests:
        add("release_to_first_request", release, requests[0]["start_mono_ns"])
    following = finish
    for event in reversed(events):
        if event["phase"] == "tool_execute":
            add("after_tool", event["end_mono_ns"], following, tool_event_id=event["event_id"])
        if event["phase"] in ("tool_execute", "model_request"):
            following = event["start_mono_ns"]
    return sorted(windows, key=lambda w: w["start_mono_ns"])


def annotate_memory(events, path, anchor):
    """Only count complete visible trees. No interpolation for short intervals."""
    if not path.is_file():
        return
    times, ends, totals = [], [], []
    with path.open("rb") as stream:
        for line in stream:
            try:
                point = json.loads(line)
                ts = point["t_mono_ns"] - anchor
                if times and ts <= times[-1]:
                    return
                processes = point["processes"]
                if not processes or point["skipped_processes"]:
                    continue
                total = tuple(sum(p[name] for p in processes) for name in ("pss_bytes", "uss_bytes"))
                end = ts + point["read_duration_ns"]
                if ends and end < ends[-1]:
                    return
                times.append(ts)
                ends.append(end)
                totals.append(total)
            except (TypeError, ValueError, KeyError):
                continue
    for event in events:
        if event["duration_ns"] is None or event["source"] == "docker_events":
            continue
        lo = bisect_left(times, event["start_mono_ns"])
        hi = max(lo, bisect_right(ends, event["end_mono_ns"]))
        window = dict(complete_points=hi - lo)
        if hi > lo:
            window.update(first_mono_ns=times[lo], last_mono_ns=times[hi - 1])
            for index, key in enumerate(("pss", "uss")):
                peak = max(range(lo, hi), key=lambda i: totals[i][index])
                window[key] = dict(
                    first_bytes=totals[lo][index],
                    last_bytes=totals[hi - 1][index],
                    peak_bytes=totals[peak][index],
                    peak_mono_ns=times[peak],
                    change_bytes=totals[hi - 1][index] - totals[lo][index] if hi - lo > 1 else None,
                )
        event["sampled_tree"] = window


def link_contexts(contexts, calls, events):
    """Only attribute content when the prepared request explicitly identifies the tool."""
    by_id = {e["event_id"]: e for e in events}
    for ctx in contexts:
        if "_tool_inputs" in ctx:
            ctx["tool_inputs"] = ctx.pop("_tool_inputs")
    ids = Counter((scope(c), c["tool_call_id"]) for c in calls)
    for call in calls:
        call["next_context_bytes"] = None
        end = by_id[call["event_id"]]["end_mono_ns"]
        if end is None:
            call["next_context_bytes_reason"] = "incomplete"
            continue
        following = next(
            ((ctx, ctx.get("tool_inputs", [])) for ctx in contexts if scope(ctx) == scope(call)
             and by_id[ctx["event_id"]]["start_mono_ns"] >= end), None
        )
        if following is None:
            call["next_context_bytes_reason"] = "no_next_request"
            continue
        ctx, tools = following
        call["next_context_event_id"] = ctx["event_id"]
        call["to_next_context_ns"] = by_id[ctx["event_id"]]["start_mono_ns"] - end
        key = call["tool_call_id"]
        matches = [size for tool_id, size in tools if tool_id == key]
        if key and ids[scope(call), key] == 1 and len(matches) == 1:
            call["next_context_bytes"] = matches[0]
        else:
            call["next_context_bytes_reason"] = "ambiguous" if matches else "no_explicit_link"
