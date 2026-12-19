"""Correlate measured content sizes with memory. Never retain message bodies."""
from collections import Counter, defaultdict
from bisect import bisect_left

from .tools import elapsed


def scope(row):
    return row.get("session_id"), row.get("model_role", "agent")


def sizes(row):
    """Keep a missing inventory distinct from an observed empty one."""
    entries = row.get("tool_inputs", row.get("_tool_inputs"))
    if entries is None:
        return None
    result = {}
    for key, size in entries:
        if not isinstance(key, str) or not key or type(size) is not int or size < 0:
            raise ValueError("Expected [tool_call_id, nonnegative bytes]")
        result[key] = None if key in result else size
    return result


def context_report(events, memory, contexts=(), calls=()):
    details = {row["event_id"]: row for rows in (contexts, calls) for row in rows}
    tools, measurements, compression = [], [], []
    timeline, matches, ambiguous = defaultdict(list), defaultdict(list), Counter()
    previous = {}
    missing = 0
    for event in sorted(events, key=lambda e: e.get("start_mono_ns") or 0):
        phase = event["phase"]
        if phase not in ("tool_execute", "context_measure", "context_compact"):
            continue
        row = {**event, **details.get(event.get("event_id"), {})}
        if phase == "tool_execute":
            tools.append(row)
            continue
        start, end = row["start_mono_ns"], row.get("end_mono_ns")
        group = scope(row)
        record = {k: row.get(k) for k in ("event_id", "session_id", "episode_id", "turn_id", "request_id")}
        record.update(model_role=group[1], start_mono_ns=start, duration_ns=elapsed(row),
                      memory=memory.window(start, end))
        for field in ("process_rss_start_bytes", "process_rss_end_bytes"):
            if row.get(field) is not None:
                record[field] = row[field]
        if phase == "context_compact":
            record.update({k: row.get(k) for k in ("before_bytes", "after_bytes", "before_count", "after_count")})
            compression.append(record)
            continue
        index = len(measurements)
        inputs = sizes(row) if elapsed(row) is not None else None
        record.update(index=index, context_bytes=row.get("context_bytes"), message_count=row.get("message_count"),
                      tool_definition_bytes=row.get("tool_definition_bytes"),
                      explicit_tool_count=None if inputs is None else len(inputs))
        if group in previous:
            prior = previous[group]
            record["since_previous_context"] = memory.window(prior["start_mono_ns"], start)
            if prior["context_bytes"] is not None and record["context_bytes"] is not None:
                record["context_delta_bytes"] = record["context_bytes"] - prior["context_bytes"]
        measurements.append(record)
        if inputs is None:
            missing += 1
        else:
            for key, size in inputs.items():
                if size is None:
                    ambiguous[group, key] += 1
                else:
                    matches[group, key].append((index, size))
        if elapsed(row) is not None:
            timeline[group].append((start, index))
            previous[group] = record

    counts = Counter((scope(row), row.get("tool_call_id")) for row in tools)
    links = []
    for row in tools:
        group, key = scope(row), row.get("tool_call_id")
        end = row.get("end_mono_ns")
        raw = row.get("combined_output_bytes")
        item = dict(event_id=row.get("event_id"), invocation_id=row.get("invocation_id", row.get("event_id")),
                    tool_call_id=key, session_id=group[0], model_role=group[1], combined_output_bytes=raw,
                    observation_bytes=row.get("observation_bytes"), appearances=[], linked_bytes=None,
                    context_multiplier=None, ambiguous_contexts=ambiguous[group, key])
        links.append(item)
        if elapsed(row) is None:
            item["reason"] = "incomplete_execution"
            continue
        candidates = timeline[group]
        pos = bisect_left(candidates, (end, -1))
        if pos == len(candidates):
            item["reason"] = "no_later_context"
            continue
        ts, idx = candidates[pos]
        item.update(next_context_index=idx, post_execution_memory=memory.window(end, ts))
        if not key or counts[group, key] != 1:
            item["reason"] = "ambiguous_call_id" if key else "missing_call_id"
            continue
        for index, size in matches[group, key]:
            if index >= idx:
                item["appearances"].append(dict(context_index=index, content_bytes=size))
        if not item["appearances"]:
            item["reason"] = "no_unique_content_link"
            continue
        item["linked_bytes"] = sum(a["content_bytes"] for a in item["appearances"])
        if type(raw) is int and raw > 0:
            item["context_multiplier"] = item["linked_bytes"] / raw
    return dict(memory_metric=memory.metric, contexts=measurements, compression=compression, tool_links=links,
                missing_inventories=missing, linked_executions=sum(bool(x["appearances"]) for x in links))
