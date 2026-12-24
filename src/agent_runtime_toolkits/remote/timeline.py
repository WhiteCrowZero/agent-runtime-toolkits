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


def lifecycle(edge, fast=()):
    """Partition the edge process window using observed adapter boundaries only."""
    meter = edge.get("meter", {})
    if not meter.get("phase_source"):
        return None
    scope = edge.get("scope", {})

    def boundary(side):
        return {"t_mono_ns": meter[side + "_ns"],
                "cpu_us": scope.get(side, {}).get("cpu.stat", {}).get("usage_usec")}

    if life := edge.get("lifetime"):
        events = {k: life.get(k) for k in ("process_start", "harness_ready", "previous", "session_start")}
        events.update(task_submit=meter.get("task_submit"), task_done=meter.get("task_done"),
                      session_closed=life["session_closed"], process_exit=life.get("process_exit"))
        labels = ("startup", None, "idle", "setup", "task", "cleanup", "shutdown")
    else:
        labels = ("startup", "waiting", "task", "shutdown")
        events = {"process_start": boundary("start"),
                  **{key: meter.get(key) for key in ("harness_ready", "task_submit", "task_done")},
                  "process_exit": boundary("end")}
    phases = {}
    for label, (first, last) in zip(labels, itertools.pairwise(events.values()), strict=True):
        if not label or first is None or last is None:
            continue
        duration = last["t_mono_ns"] - first["t_mono_ns"]
        if duration < 0:
            raise ValueError("Out-of-order edge lifecycle")
        cpu = None
        if first.get("cpu_us") is not None and last.get("cpu_us") is not None:
            cpu = last["cpu_us"] - first["cpu_us"]
            if cpu < 0:
                # Close cgroup reads may observe a delayed per-CPU flush.
                cpu = None
        phases[label] = {"wall_ns": duration, "cpu_us": cpu}
        if meter.get("phase_memory"):
            readings = [p["memory_bytes"] for p in fast
                        if first["t_mono_ns"] <= p["t_mono_ns"] <= last["t_mono_ns"]]
            readings.extend(point["memory_bytes"] for point in (first, last)
                            if point.get("memory_bytes") is not None)
            phases[label]["sampled_peak_bytes"] = max(readings, default=None)
            phases[label]["end_memory_bytes"] = last.get("memory_bytes")
    result = {"source": meter["phase_source"], "events": events, "phases": phases}
    if life:
        result.update({k: life[k] for k in ("process_id", "sequence", "restart", "session_id")})
    return result


def io_delta(first, last):
    def parse(lines):
        devices = {}
        for row in lines.splitlines():
            if row.strip():
                name, *values = row.split()
                devices[name] = {k: int(v) for k, v in (s.split("=") for s in values)}
        return devices

    before = parse(first)
    return "\n".join(dev + " " + " ".join(f"{k}={v - before.get(dev, {}).get(k, 0)}" for k, v in fields.items())
                     for dev, fields in parse(last).items())


def session_window(edge, fast, details):
    """Keep the original snapshots and split lifetime samples from task counters."""
    life, meter = edge["lifetime"], edge["meter"]
    if meter["samples"] != len(fast):
        edge["decode_error"] = True
    start, end = meter["start_ns"], meter["end_ns"]

    def inside(row):
        return start < row["t_mono_ns"] < end

    # A read straddling the closing snapshot is not ordered relative to it.
    samples, outside = [], []
    for row in fast:
        finished = row["t_mono_ns"] + (row.get("read_duration_ns") or 0)
        if inside(row) and finished < end:
            samples.append(row)
        else:
            outside.append(row)
    for name in ("scope", "observer"):
        group = edge.get(name)
        if not group:
            continue
        first, last = group["start"], group["end"]
        life[name] = {"start": first, "end": last}
        if not all("usage_usec" in r.get("cpu.stat", {}) and "memory.current" in r for r in (first, last)):
            edge["decode_error"] = True
            continue
        if name == "scope":
            for index, row in ((0, first), (len(samples) + 1, last)):
                cpu = row["cpu.stat"]
                samples.insert(index, dict(t_mono_ns=row["t_mono_ns"], cpu_us=cpu["usage_usec"],
                                           user_us=cpu.get("user_usec"), system_us=cpu.get("system_usec"),
                                           memory_bytes=row.get("memory.current"), read_duration_ns=None))
        # Resource readers use end.cpu.stat for a case. Do not expose a process peak as a task peak.
        group["end"] = {k: v for k, v in last.items() if k not in ("memory.peak", "pids.peak")}
        group["end"]["cpu.stat"] = {k: v - first["cpu.stat"][k] for k, v in last["cpu.stat"].items()
                                      if k in first["cpu.stat"]}
        if "io.stat" in first and "io.stat" in last:
            group["end"]["io.stat"] = io_delta(first["io.stat"], last["io.stat"])
    for i, row in enumerate(samples):
        row["seq"] = i
    meter["segment_samples"], meter["samples"] = meter["samples"], len(samples)
    return samples, [r for r in details if inside(r)], outside, [r for r in details if not inside(r)]
