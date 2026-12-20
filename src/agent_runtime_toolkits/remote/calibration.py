"""Fixture-only control factors. A single run cannot qualify a whole deployment."""

import itertools

from ..config import ConfigError

# Edge sampling, native hooks, route, content recording.
CONTROLS = {
    "S0": ("off", "default", "gateway", True),
    "S1": ("core", "default", "gateway", True),
    "S2": ("full", "milestones", "gateway", True),
    "G0": ("off", "default", "direct_fixture", False),
    "G1": ("off", "detailed", "direct_fixture", False),
    "G2": ("off", "default", "gateway", True),
    "G3": ("off", "default", "gateway", False),
    "G4": ("off", "milestones", "gateway", True),
}


def configure(base, group):
    if group is None:
        return base
    if base["mode"] != "fixed_sse" or group not in CONTROLS:
        raise ConfigError("Named controls require the fixed upstream")
    sampling, hooks, route, capture = CONTROLS[group]
    return dict(
        base,
        calibration=True,
        control_group=group,
        native_required=hooks == "milestones",
        collection=dict(base["collection"], edge_profile=sampling, native_events=hooks),
        model_trace=dict(base["model_trace"], route=route, gateway_capture=capture),
    )


def compare(off, on):
    """One pair. Include only comparable, directly observed quantities."""
    if (
        not all(r.get("archive_ok") and r.get("verified") and r.get("task_checked") for r in (off, on))
        or any(off.get(k) != on.get(k) for k in ("case", "runtime", "tools"))
        or off.get("tools") != 1
    ):
        return {"status": "unverified", "reason": "different or incomplete work"}
    values = {}
    for metric in ("cpu_us", "kernel_peak_bytes", "harness_wall_ns"):
        baseline, measured = off.get(metric), on.get(metric)
        if not baseline or measured is None:
            continue
        values[metric] = max(0, measured - baseline) * 100 / baseline
        observer = on.get("observer_" + metric.removeprefix("kernel_"))
        if observer is not None:
            values["observer_" + metric] = observer * 100 / baseline
            values["combined_" + metric] = max(0, measured + observer - baseline) * 100 / baseline
    return {
        "status": "exceeded" if any(v > 5 for v in values.values()) else "unverified",
        "percent": values,
        "limit_pct": 5,
        "unverified": [
            "idle",
            "mean_memory",
            "local_active",
            "latency_p95",
            "network",
            "io",
            "meter_error",
            "workload_equivalence",
        ],
    }


def idle_metrics(rows):
    if len(rows) < 2:
        return None
    data = {}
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
    ratios = {}
    issues = []
    for key in ("cpu_us", "memory_bytes", "sampled_peak_bytes"):
        baseline = off["harness"][key]
        measured = on["harness"][key]
        observer = on["observer"][key]
        if baseline <= 0:
            issues.append(key)
            continue
        ratios[key] = max(0, measured - baseline) * 100 / baseline
        ratios["observer_" + key] = observer * 100 / baseline
        ratios["combined_" + key] = max(0, measured + observer - baseline) * 100 / baseline
    return {
        "status": "exceeded" if any(v > 5 for v in ratios.values()) else "unverified",
        "percent": ratios,
        "off": off,
        "on": on,
        "zero_baseline": issues,
    }


def pairs(paths):
    import json

    from .evidence import check_run, lines

    output = []
    for off_path, on_path in zip(paths[::2], paths[1::2], strict=True):
        plans = [json.loads((p / "plan.json").read_bytes()) for p in (off_path, on_path)]
        a, b = plans
        if (
            a.get("control_group") != "S0"
            or b.get("control_group") != "S2"
            or any(
                a.get(k) != b.get(k)
                for k in ("mode", "model", "deployment", "cases", "scenes", "idle_seconds", "routes")
            )
        ):
            raise ConfigError("Expected matched S0 and S2 plans")
        indexes = [{r["case"]: r for r in lines(p / "batch.jsonl")} for p in (off_path, on_path)]
        for case in a["cases"]:
            pair = {"case": case, "off": str(off_path), "on": str(on_path), "status": "unverified"}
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
            if edge[0]["node"]["boot_id"] != edge[1]["node"]["boot_id"]:
                continue
            if a.get("idle_seconds"):
                pair.update(compare_idle(*(idle_metrics(e.get("idle", [])) for e in edge)), window="idle")
            else:
                pair.update(compare(*cases), window="task")
    return {
        "pairs": output,
        "overhead_verified": False,
        "limit_pct": 5,
        "exceeded": sum(p["status"] == "exceeded" for p in output),
    }
