"""Fixture-only control factors. A single run cannot qualify a whole deployment."""

import itertools
import math
from statistics import median

from ..config import ConfigError

# Edge sampling, route, gateway recording. Direct access is fixture-only.
CONTROLS = {
    "S0": ("off", "gateway", True),
    "S1": ("core", "gateway", True),
    "S2": ("full", "gateway", True),
    "G0": ("off", "direct_fixture", False),
    "G2": ("off", "gateway", True),
    "G3": ("off", "gateway", False),
}


def configure(base, group):
    if group is None:
        return base
    if base["mode"] != "fixed_sse" or group not in CONTROLS:
        raise ConfigError("Named controls require the fixed upstream")
    sampling, route, capture = CONTROLS[group]
    return dict(
        base,
        calibration=True,
        control_group=group,
        collection=dict(base["collection"], edge_profile=sampling),
        model_trace=dict(base["model_trace"], route=route, gateway_capture=capture),
    )


LIMIT = 5


def change(baseline, measured):
    if baseline is None or baseline <= 0 or measured is None:
        return None
    return (measured - baseline) * 100 / baseline


def screen(values):
    if not values:
        return "unverified"
    if any(v is not None and v > LIMIT for v in values.values()):
        return "exceeded"
    return "unverified" if None in values.values() else "within_limit"


def meter_cost(baseline_us, off_ns, on_ns):
    if not baseline_us or baseline_us < 0 or None in (off_ns, on_ns):
        return {}
    baseline_ns = baseline_us * 1000
    return {"meter_cpu": 100 * on_ns / baseline_ns,
            "incremental_meter_cpu": 100 * (on_ns - off_ns) / baseline_ns}


def compare(off, on):
    """Separate the change in the agent from the cost of collecting it."""
    if (
        not all(r.get("archive_ok") and r.get("verified") and r.get("execution_status") == "completed" for r in (off, on))
        or any(off.get(k) != on.get(k) for k in ("case", "runtime", "tools", "requests"))
        or off.get("tools") != 1
    ):
        return {"status": "unverified", "reason": "different or incomplete work"}
    agent = {k: change(off.get(k), on.get(k)) for k in ("cpu_us", "kernel_peak_bytes", "harness_wall_ns")}
    observer = {}
    for key, base in (("observer_cpu_us", "cpu_us"), ("observer_peak_bytes", "kernel_peak_bytes")):
        a, b = off.get(key), on.get(key)
        if a is not None and b is not None and off.get(base):
            observer[key] = (b - a) * 100 / off[base]
    # CLOCK_PROCESS_CPUTIME_ID excludes the driver, frame bridge and measured child.
    cost = meter_cost(off.get("cpu_us"), off.get("meter_cpu_ns"), on.get("meter_cpu_ns"))

    def absolute(row):
        return dict(harness={k: row.get(k) for k in agent}, meter_cpu_ns=row.get("meter_cpu_ns"),
                    observer={"cpu_us": row.get("observer_cpu_us"), "kernel_peak_bytes": row.get("observer_peak_bytes")})

    return dict(status=screen(agent), percent=agent, observer_delta_percent=observer,
                meter_percent=cost, meter_status=screen(cost),
                off_metrics=absolute(off), on_metrics=absolute(on),
                limit_pct=LIMIT, overhead_verified=False)


def idle_metrics(rows):
    if len(rows) < 2:
        return None
    data = {}
    if "meter_cpu_ns" in rows[0] and "meter_cpu_ns" in rows[-1]:
        data["meter_cpu_ns"] = rows[-1]["meter_cpu_ns"] - rows[0]["meter_cpu_ns"]
    for role in ("harness", "observer"):
        samples = [r[role] for r in rows]
        duration = samples[-1]["t_mono_ns"] - samples[0]["t_mono_ns"]
        integral = sum(
            (b["t_mono_ns"] - a["t_mono_ns"]) * a["memory.current"] for a, b in itertools.pairwise(samples)
        )
        if duration <= 0:
            return None
        data[role] = {
            "wall_ns": duration,
            "cpu_us": samples[-1]["cpu.stat"]["usage_usec"] - samples[0]["cpu.stat"]["usage_usec"],
            "memory_bytes": integral // duration,
            "sampled_peak_bytes": max(s["memory.current"] for s in samples),
        }
    return data


def compare_idle(off, on):
    if not off or not on:
        return {"status": "unverified"}
    ratios, observer = {}, {}
    for key in ("cpu_us", "memory_bytes", "sampled_peak_bytes"):
        baseline = off["harness"][key]
        ratios[key] = change(baseline, on["harness"][key])
        if baseline > 0:
            observer[key] = (on["observer"][key] - off["observer"][key]) * 100 / baseline
    cost = meter_cost(off["harness"]["cpu_us"], off.get("meter_cpu_ns"), on.get("meter_cpu_ns"))
    return dict(status=screen(ratios), percent=ratios, observer_delta_percent=observer,
                meter_percent=cost, meter_status=screen(cost),
                off_metrics=off, on_metrics=on, overhead_verified=False,
                zero_baseline=[key for key, v in ratios.items() if v is None])


def distribution(values):
    """Signed paired effects and a distribution-free one-sided 95% upper bound on the median."""
    xs = sorted(x for x in values if x is not None)
    n = len(xs)
    if not n:
        return {"n": 0}
    # P(X_(k) >= population median) >= P(Bin(n, 0.5) <= k-1).
    cumulative = 0
    upper = None
    for i, x in enumerate(xs):
        cumulative += math.comb(n, i)
        if cumulative * 100 >= 95 * (1 << n):
            upper = x
            break
    return dict(n=n, median=median(xs), median_upper_95=upper, p95=xs[math.ceil(n * .95) - 1],
                above_limit=sum(x > LIMIT for x in xs))


def summarize(rows):
    groups = {}
    for row in rows:
        key = (row["window"], row["case"], row["harness"], row["workload"], row["task_id"], row["trial"])
        groups.setdefault(key, []).append(row)
    summary = []
    for group in groups.values():
        result = {k: group[0][k] for k in ("window", "case", "harness", "workload", "task_id", "trial")}
        result["pairs"] = len(group)
        for field in ("percent", "meter_percent", "observer_delta_percent"):
            keys = sorted({k for row in group for k in row.get(field, {})})
            result[field] = {k: distribution([row.get(field, {}).get(k) for row in group]) for k in keys}
        summary.append(result)
    return summary


def pairs(paths):
    import json

    from .evidence import check_run, lines

    output = []
    seen = set()
    reference = boot = None
    for off_path, on_path in zip(paths[::2], paths[1::2], strict=True):
        plans = [json.loads((p / "plan.json").read_bytes()) for p in (off_path, on_path)]
        a, b = plans
        if (
            a.get("mode") != "fixed_sse"
            or a.get("control_group") != "S0"
            or b.get("control_group") != "S2"
            or a["collection"].get("edge_profile") != "off"
            or b["collection"].get("edge_profile") != "full"
            or dict(a, batch_id=b["batch_id"], control_group="S2",
                    collection=dict(a["collection"], edge_profile="full")) != b
        ):
            raise ConfigError("Expected matched S0 and S2 plans")
        settings = {k: v for k, v in a.items() if k != "batch_id"}
        if reference is not None and reference != settings:
            raise ConfigError("Summarize different plans separately")
        reference = settings
        for plan in plans:
            if plan["batch_id"] in seen:
                raise ConfigError("Do not reuse a batch in multiple pairs")
            seen.add(plan["batch_id"])
        indexes = [{r["case"]: r for r in lines(p / "batch.jsonl")} for p in (off_path, on_path)]
        for case in a["cases"]:
            pair = {"case": case, "off": str(off_path), "on": str(on_path), "status": "unverified"}
            h, w, task = a["cases"][case]
            pair.update(harness=h, workload=w, task_id=task, trial=a["trials_by_case"][case]["trial"],
                        window="idle" if a.get("idle_seconds") else "task")
            output.append(pair)
            if not all(case in index for index in indexes):
                continue
            cases = [
                check_run(p, plan, index[case])
                for p, plan, index in zip((off_path, on_path), plans, indexes, strict=True)
            ]
            if not all(r["archive_ok"] for r in cases):
                continue
            edge = [
                json.loads((p / r["reference"] / "observer/meter.json").read_bytes())
                for p, r in zip((off_path, on_path), cases, strict=True)
            ]
            device = edge[0]["node"]["boot_id"]
            if not device or device != edge[1]["node"]["boot_id"]:
                pair["reason"] = "different edge boots"
                continue
            if boot is not None and boot != device:
                raise ConfigError("Summarize different edge boots separately")
            boot = device
            if any(e["meter"].get("errors") or e["meter"].get("dropped") or e["meter"].get("missed")
                   for e in edge) or not edge[1]["meter"].get("samples") or edge[0]["meter"].get("samples"):
                pair["reason"] = "sampling error or wrong profile"
                continue
            if not cases[1]["collection_complete"] or cases[0].get("runtime") != cases[1].get("runtime"):
                pair["reason"] = "incomplete collection or different runtimes"
                continue
            actions = [lines(p / r["reference"] / "tools.jsonl") for p, r in zip((off_path, on_path), cases)]
            if (any(len(t) != 1 or not t[0]["ok"] for t in actions)
                    or actions[0][0]["action"] != actions[1][0]["action"]
                    or any(not r["verified"] or r["execution_status"] != "completed"
                           or r["requests"] != 2 or r["model_http_status"] != [200, 200] for r in cases)):
                pair["reason"] = "different or incomplete fixture work"
                continue
            if a.get("idle_seconds"):
                if any(len(e.get("idle", [])) != a["idle_seconds"] + 1 for e in edge):
                    pair["reason"] = "incomplete idle window"
                    continue
                pair.update(compare_idle(*(idle_metrics(e.get("idle", [])) for e in edge)), window="idle")
            else:
                pair.update(compare(*cases), window="task")
    return {
        "pairs": output,
        "summary": summarize(output),
        "meter_exceeded": sum(p.get("meter_status") == "exceeded" for p in output),
        "meter_unverified": sum(p.get("meter_status", "unverified") == "unverified" for p in output),
        "unverified": sum(p["status"] == "unverified" for p in output),
        "overhead_verified": False,
        "limit_pct": LIMIT,
        "exceeded": sum(p["status"] == "exceeded" for p in output),
    }
