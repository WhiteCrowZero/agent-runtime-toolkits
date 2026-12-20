"""Use only edge clocks. Redistribute counters across second boundaries explicitly."""

import bisect
import itertools
from datetime import datetime


def align(name, edge, points):
    node = edge.get("node", {})
    times = [p["t_mono_ns"] for p in points]
    events = []
    for source in ("events", "default_events"):
        for mark in edge.get(source, []):
            mark = dict(mark, stream=source)
            events.append(mark)
            t = mark.get("mono_ns") if name != "oh-my-pi" else None
            if t is None:
                wall = mark.get("utc_ms", mark.get("time"))
                if "@timestamp" in mark:
                    wall = datetime.fromisoformat(mark["@timestamp"]).timestamp() * 1000
                if not isinstance(wall, (float, int)) or not node:
                    continue
                t = int(wall * 1e6) - node["utc_ns"] + node["mono_ns"]
                mark.update(estimated_from_wall_clock=True, sync_error_ns=node["sync_error_ns"])
            mark["edge_ns"] = t
            if times:
                i = bisect.bisect_left(times, t)
                nearest = min({max(0, i - 1), min(i, len(times) - 1)}, key=lambda j: abs(times[j] - t))
                mark.update(sample_seq=nearest, sample_offset_ns=times[nearest] - t)
    return events


def windows(points, period_ms, events):
    if not points:
        return []
    start = points[0]["t_mono_ns"]
    end = points[-1]["t_mono_ns"]
    size = 10**9
    rows = [
        {
            "start_ns": t,
            "end_ns": min(t + size, end),
            "samples": 0,
            "covered_ns": 0,
            "cpu_us_estimate": 0.0,
            "memory_byte_ns": 0,
            "sampled_peak_bytes": None,
            "events": [],
        }
        for t in range(start, end, size)
    ]
    for i, event in enumerate(events):
        t = event.get("edge_ns")
        if t is not None and start <= t < end:
            rows[(t - start) // size]["events"].append(i)
    for a, b in itertools.pairwise(points):
        pos, stop = a["t_mono_ns"], b["t_mono_ns"]
        gap = stop - pos
        if gap <= 0:
            raise ValueError("Unordered fast samples")
        row = rows[(pos - start) // size]
        row["samples"] += 1
        row["sampled_peak_bytes"] = max(row["sampled_peak_bytes"] or 0, a["memory_bytes"])
        if gap > period_ms * 2_000_000:
            continue
        while pos < stop:
            row = rows[(pos - start) // size]
            span = min(row["end_ns"], stop) - pos
            row["covered_ns"] += span
            row["memory_byte_ns"] += span * a["memory_bytes"]
            row["cpu_us_estimate"] += (b["cpu_us"] - a["cpu_us"]) * span / gap
            pos += span
    for row in rows:
        if row["covered_ns"]:
            row["memory_mean_bytes"] = row["memory_byte_ns"] // row["covered_ns"]
            row["mean_cores"] = row["cpu_us_estimate"] * 1000 / row["covered_ns"]
    return rows
