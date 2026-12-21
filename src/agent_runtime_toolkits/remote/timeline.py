"""Use only edge clocks. Redistribute counters across second boundaries explicitly."""

import itertools


def windows(points, period_ms):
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
        }
        for t in range(start, end, size)
    ]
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
