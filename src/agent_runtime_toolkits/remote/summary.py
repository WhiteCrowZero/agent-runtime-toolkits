"""Task-weighted summaries; comparisons use exactly one run per common task/trial."""
from collections import Counter, defaultdict
from math import ceil, isfinite
from statistics import mean, median, pstdev


def distribution(values):
    values = sorted(v for v in values if isinstance(v, (int, float)) and isfinite(v))
    n = len(values)
    if not n:
        return {"n": 0}
    return dict(n=n, mean=mean(values), median=median(values), stddev=pstdev(values),
                p90=values[ceil(n * .90) - 1], p95=values[ceil(n * .95) - 1])


def score(row):
    metrics = row.get("native_metrics", {})
    if row.get("evaluation_status") != "completed" or row.get("judge", {}).get("simulated"):
        return None
    key = {"simuhome": "score", "alfworld-visual": "average_points", "tau2-bench": "reward"}
    value = metrics.get(key[row["workload"]])
    return value if isinstance(value, (int, float)) and 0 <= value <= 1 else None


def passed(row):
    return row.get("execution_status") == "completed" and score(row) == 1


def measures(rows):
    values = defaultdict(list)
    for r in rows:
        if not r.get("archive_ok"):
            continue
        for key in ("cpu_us", "harness_wall_ns", "memory_change_bytes", "sampled_peak_bytes",
                    "tokens", "requests", "model_time_ns", "tools", "tool_time_ns", "tool_failures"):
            if key == "tokens" and r.get("usage_missing"):
                continue
            values[key].append(r.get(key))
        values["native_score"].append(score(r))
        values["request_ttft_ns"].extend(r.get("first_content_latency_ns", []))
        values["request_response_ns"].extend(r.get("response_latency_ns", []))
        for name, counts in r.get("application_bytes_at_server", {}).items():
            for direction, value in counts.items():
                values[f"{name}_{direction}_bytes"].append(value)
        for line in (r.get("io_by_device") or "").splitlines():
            if line.strip():
                device, *fields = line.split()
                for field in fields:
                    key, value = field.split("=", 1)
                    values[f"io.{device}.{key}"].append(int(value))
        life = r.get("lifecycle") or {}
        for phase, stats in life.get("phases", {}).items():
            for key, value in stats.items():
                values[f"{phase}_{key}"].append(value)
        for phase, point in life.get("events", {}).items():
            if point:
                values[phase + "_memory_bytes"].append(point.get("memory_bytes"))
    return {key: distribution(series) for key, series in values.items()}


def lifetimes(rows):
    groups = defaultdict(list)
    for r in rows:
        if r.get("process_id"):
            groups[r["process_id"]].append(r)
    output = []
    for pid, members in groups.items():
        ordered = sorted(members, key=lambda r: r["sequence"])
        points = [(r.get("lifecycle") or {}).get("events", {}) for r in ordered]
        start = (points[0].get("harness_ready") or {}).get("memory_bytes")
        end = (points[-1].get("session_closed") or {}).get("memory_bytes")
        output.append(dict(process_id=pid, restart=ordered[0]["restart"], tasks=len(ordered),
                           first_sequence=ordered[0]["sequence"], last_sequence=ordered[-1]["sequence"],
                           memory_growth_bytes=end-start if None not in (start, end) else None,
                           observed_exit=bool(points[-1].get("process_exit"))))
    return output


def summarize(cases, harnesses):
    groups = defaultdict(lambda: {h: [] for h in harnesses})
    for r in cases:
        groups[r["workload"]][r["harness"]].append(r)
    output = {}
    for workload, by_harness in groups.items():
        eligible = {}
        for h, rows in by_harness.items():
            counts = Counter((r["task_id"], r["trial"]) for r in rows)
            eligible[h] = {(r["task_id"], r["trial"]): r for r in rows
                           if passed(r) and r.get("collection_complete") and r.get("archive_ok")
                           and counts[r["task_id"], r["trial"]] == 1}
        common = set.intersection(*(set(m) for m in eligible.values())) if len(eligible) > 1 else set()
        summary = {}
        for h, rows in by_harness.items():
            n = len(rows)
            started = sum(r["status"] != "missing" for r in rows)
            success = sum(passed(r) for r in rows)
            timeouts = sum(r["status"] in ("timeout", "idle_timeout") for r in rows)
            scored = sum(score(r) is not None for r in rows)
            summary[h] = dict(planned=n, started=started, scored=scored, successes=success, timeouts=timeouts,
                              success_rate=success/n if n and scored else None,
                              scored_success_rate=success/scored if scored else None,
                              timeout_rate=timeouts/started if started else None,
                              statuses=dict(Counter(r["status"] for r in rows)),
                              all_tasks=measures(rows), paired_success=measures(eligible[h][key] for key in common),
                              lifetimes=lifetimes(rows))
        output[workload] = dict(common_success_count=len(common), common_success=sorted(common), harnesses=summary)
    return output
