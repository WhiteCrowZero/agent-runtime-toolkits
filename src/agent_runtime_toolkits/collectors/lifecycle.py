"""Offline memory windows. Each series has one clock, membership and metric."""
from bisect import bisect_left, bisect_right
import json
from statistics import median

PHASES = {"launch", "initialize", "model_init", "ready", "session", "episode", "idle",
          "shutdown", "session_destroy", "launch_to_release", "release_to_first_request", "released"}


class MemorySeries:
    def __init__(self):
        self.starts, self.ends, self.values = [], [], []
        self.cpu_us = []
        self.metric = self.identity = None
        self.skipped = 0

    @classmethod
    def load(cls, path, anchor=0):
        series = cls()
        with path.open("rb") as stream:
            for line in stream:
                point = json.loads(line)
                ts = point["t_mono_ns"] - anchor
                end = ts + point["read_duration_ns"]
                if "processes" in point:
                    identity = ("tree", point.get("instance_id"))
                    metric = "tree_pss_bytes"
                    processes = point["processes"]
                    value = None
                    if processes and not point["skipped_processes"] and all(
                            type(p.get("pss_bytes")) is int for p in processes):
                        value = sum(p["pss_bytes"] for p in processes)
                else:
                    identity = (point["scope"], point.get("pid"), point.get("start_ticks"))
                    metric = {"root_pid": "rss_bytes", "cgroup_v2": "memory_current_bytes"}[identity[0]]
                    value = point[metric]
                if series.identity is not None and series.identity != identity:
                    raise ValueError("Cannot mix memory series")
                series.identity, series.metric = identity, metric
                if value is None:
                    series.skipped += 1
                    continue
                if type(value) is not int or value < 0 or end < ts or (series.ends and ts < series.ends[-1]):
                    raise ValueError("Invalid memory sample")
                series.starts.append(ts)
                series.ends.append(end)
                series.values.append(value)
                series.cpu_us.append(point.get("cpu_us") if "processes" not in point else None)
        return series

    def idle_baseline(self, start, end, whole):
        """Avoid charging delayed initialization or reclamation to the next episode."""
        if whole["points"] < 2:
            return dict(bytes=None, reason="insufficient_samples")
        # Keep the whole idle window for audit. For longer spans, only use its
        # final third, chosen by time so missing samples cannot shift it earlier.
        tail = whole["points"] >= 6
        begin = end - (end-start)//3 if tail else start
        region = self.window(begin, end) if tail else whole
        result = dict(bytes=None, start_mono_ns=begin, points=region["points"], max_range_fraction=0.05)
        if region["points"] < 2:
            return dict(result, reason="insufficient_samples")
        value = region["median_bytes"]
        result.update(median_bytes=value, range_bytes=region["range_bytes"])
        if region["range_bytes"] > value * result["max_range_fraction"]:
            return dict(result, reason="unstable_idle")
        return dict(result, bytes=value)

    def window(self, start, end):
        if start is None or end is None or end < start:
            return {"points": 0, "reason": "incomplete_interval"}
        lo, hi = bisect_left(self.starts, start), bisect_right(self.ends, end)
        values = self.values[lo:hi]
        if not values:
            return {"points": 0, "reason": "no_complete_sample"}
        times = self.starts[lo:hi]
        span = times[-1] - times[0]
        # Trapezoids cover only the observed part, never extrapolate to boundaries.
        area = sum((b-a) * (x+y) / 2 for a, b, x, y in
                   zip(times, times[1:], values, values[1:])) if span else None
        cpu_delta = None
        counters = self.cpu_us[lo:hi]
        if span and len(counters) == len(values) and all(type(v) is int and v >= 0 for v in counters):
            if all(x <= y for x, y in zip(counters, counters[1:])):
                cpu_delta = counters[-1] - counters[0]
        return dict(cpu_delta_us=cpu_delta,
                    cpu_mean_cores=cpu_delta*1000/span if cpu_delta is not None else None,
                    points=len(values), first_bytes=values[0], last_bytes=values[-1],
                    peak_bytes=max(values), peak_mono_ns=times[values.index(max(values))],
                    median_bytes=median(values), range_bytes=max(values)-min(values),
                    first_mono_ns=times[0], last_mono_ns=times[-1], observed_ns=span,
                    max_gap_ns=max((b-a for a, b in zip(times, times[1:])), default=None),
                    change_bytes=values[-1]-values[0] if span else None,
                    mean_bytes=area/span if span else None, byte_seconds=area/1e9 if span else None)


def lifecycle(events, memory):
    """Idle and episode spans must be explicitly supplied by the same runtime."""
    phases = []
    for event in events:
        if event["phase"] not in PHASES or event.get("source") == "docker_events":
            continue
        row = {k: event.get(k) for k in ("phase", "event_id", "session_id", "episode_id",
                                         "start_mono_ns", "end_mono_ns")}
        row["memory"] = memory.window(row["start_mono_ns"], row["end_mono_ns"])
        if row["phase"] == "idle":
            row["baseline"] = memory.idle_baseline(row["start_mono_ns"], row["end_mono_ns"], row["memory"])
        phases.append(row)
    phases.sort(key=lambda x: x["start_mono_ns"])
    episodes = []
    timeline = [p for p in phases if p["phase"] in ("idle", "episode")]
    for i, task in enumerate(timeline):
        if task["phase"] != "episode":
            continue
        result = dict(session_id=task["session_id"], episode_id=task["episode_id"],
                      extra_bytes=None, retained_bytes=None, recovery=None)
        episodes.append(result)
        left, right = task["start_mono_ns"], task["end_mono_ns"]
        if right is None or right < left:
            result["reason"] = "incomplete_episode"
            continue
        if any(p is not task and p["start_mono_ns"] < right and
               (p["end_mono_ns"] is None or p["end_mono_ns"] > left) for p in timeline):
            result["reason"] = "overlapping_runtime_activity"
            continue

        def baseline(index):
            if not 0 <= index < len(timeline):
                return None
            idle = timeline[index]
            if (idle["phase"] != "idle" or idle["session_id"] != task["session_id"]
                    or idle["memory"]["points"] < 2):
                return None
            if any(p["phase"] == "episode" and p["start_mono_ns"] < idle["end_mono_ns"]
                   and (p["end_mono_ns"] is None or p["end_mono_ns"] > idle["start_mono_ns"])
                   for p in timeline):
                return None
            return idle["baseline"]["bytes"]

        before, after = baseline(i-1), baseline(i+1)
        result.update(idle_before_bytes=before, idle_after_bytes=after)
        peak = task["memory"].get("peak_bytes")
        if before is not None and peak is not None:
            result["extra_bytes"] = peak - before
        if before is not None and after is not None:
            result["retained_bytes"] = after - before
            if peak is not None and peak > before:
                result["recovery"] = (peak - after) / (peak - before)
        if before is None or after is None:
            result["reason"] = "missing_idle_baseline"
        elif peak is None or peak <= before:
            result["reason"] = "no_positive_sampled_increase"
    return dict(metric=memory.metric, skipped_samples=memory.skipped, phases=phases, episodes=episodes)
