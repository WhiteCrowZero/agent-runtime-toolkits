"""Decode A's counters only after upload. No arithmetic between machines."""

import base64
import io
import itertools
import json
import re
import struct
from collections import Counter

from ..edge.gateway import encode
from ..edge.runner import HARNESSES, WORKLOADS
from .plan import digest
from .plan import plan as expand
from .timeline import align, windows


def decode_detail(raw):
    stream = io.BytesIO(raw)
    while line := stream.readline():
        if line.startswith(b"#"):
            row = target = {"t_mono_ns": int(line[1:]), "processes": [], "missing": {}}
        elif line.startswith(b"@"):
            name, length = line[1:].decode().split()
            if int(length) < 0:
                target["missing"][name] = int(length)
            else:
                target[name] = stream.read(int(length)).decode(errors="replace")
        elif line.startswith(b"P"):
            pid, ticks = map(int, line[1:].split())
            target = {"pid": pid, "start_ticks": ticks, "missing": {}}
        elif line.startswith(b"E"):
            end, duration = map(int, line[1:].split())
            target.update(smaps_duration_ns=duration, stable=end == target["start_ticks"] and end > 0)
            for file in ("status", "smaps_rollup", "io"):
                values = {}
                for entry in target.pop(file, "").splitlines():
                    key, _, value = entry.partition(":")
                    if value.strip().split() and value.strip().split()[0].isdecimal():
                        values[key] = int(value.split()[0])
                target[file] = values
            smaps = target["smaps_rollup"]
            if target["stable"] and all(k in smaps for k in ("Rss", "Pss", "Private_Clean", "Private_Dirty")):
                target.update(
                    rss_bytes=smaps["Rss"] * 1024,
                    pss_bytes=smaps["Pss"] * 1024,
                    uss_bytes=(smaps["Private_Clean"] + smaps["Private_Dirty"]) * 1024,
                )
            row["processes"].append(target)
            target = row
        elif line.startswith(b"!"):
            elapsed, skipped = map(int, line[1:].split())
            yield dict(row, duration_ns=elapsed, skipped=skipped)
        else:
            raise ValueError("Malformed detail stream")


def decode_fast(raw):
    fields = ("t_mono_ns", "read_duration_ns", "cpu_us", "user_us", "system_us", "memory_bytes")
    return [dict(zip(fields, entry), seq=i) for i, entry in enumerate(struct.iter_unpack("=6q", raw))]


def chain(requests, tools):
    used = set()
    for tool in tools:
        matches = []
        for req in requests:
            if req["start_ns"] > tool["start_ns"] or not req["ok"]:
                continue
            for call in req.get("calls", []):
                if not call["name"].lower().endswith("workload") or not call["id"] or call["id"] in used:
                    continue
                if tool["native_id"] and tool["native_id"] != call["id"]:
                    continue
                try:
                    if json.loads(call["arguments"]).get("action") == tool["action"]:
                        matches.append((req["request_id"], call["id"]))
                except (ValueError, AttributeError):
                    pass
        tool["candidates"] = matches
        if len(matches) == 1:
            tool["request_id"], tool["tool_call_id"] = matches[0]
            used.add(tool["tool_call_id"])
        tool["feedback_request"] = next(
            (
                r["request_id"]
                for r in requests
                if r["start_ns"] >= tool["end_ns"] and tool["receipt"] in r["feedback"]
            ),
            None,
        )


def assess(plan, edge, requests, tools, fast, details):
    scope, meter = edge.get("scope", {}), edge.get("meter", {})
    end = scope.get("end", {})
    checks = []
    if (
        not scope.get("verified")
        or scope.get("cleanup_errno")
        or scope.get("oom_kill") != 0
        or "usage_usec" not in end.get("cpu.stat", {})
        or "memory.current" not in end
    ):
        checks.append("scope")
    if (
        not fast
        or meter.get("samples") != len(fast)
        or any(meter.get(k) for k in ("errors", "missed", "dropped"))
    ):
        checks.append("sampling")
    if "io.stat" not in end:
        checks.append("io.stat")
    if not any("pss_bytes" in p and p["io"] for row in details for p in row["processes"]):
        checks.append("process_memory_io")
    if not details or not all("/proc/net/dev" in row and "/proc/diskstats" in row for row in details):
        checks.append("system")
    if edge.get("observer", {}).get("cleanup_errno") or not edge.get("observer"):
        checks.append("observer")
    if plan.get("native_required") and not (edge.get("events") or edge.get("default_events")):
        checks.append("native_events")
    if any(e.get("type") == "drops" and e.get("count") for e in edge.get("events", [])):
        checks.append("native_drops")
    if not requests or not all(r.get("input") and not r["dropped_bytes"] for r in requests):
        checks.append("trace")
    linked = bool(tools) and all(t.get("tool_call_id") and t.get("feedback_request") for t in tools)
    if not linked:
        checks.append("feedback")
    status = edge.get("error")
    if not status and (meter.get("exit_code") != 0 or meter.get("driver_status") or meter.get("cancelled")):
        status = "execution"
    if (
        not status
        and plan["calibration"]
        and (plan["model_trace"]["route"] == "direct_fixture" or not plan["model_trace"]["gateway_capture"])
    ):
        status = "control" if tools and all(t["ok"] for t in tools) else "task"
    if meter.get("cancelled") == 14:
        status = "timeout"
    elif requests and not requests[-1]["ok"]:
        status = "model"
    if not status and (not requests or not requests[-1]["ok"]):
        status = "model"
    if not status and (not tools or not all(t["ok"] for t in tools)):
        status = "task"
    if not status and not linked:
        status = "feedback"
    if (
        not status
        and plan["mode"] == "fixed_sse"
        and (len(tools) != 1 or sum(r["ok"] for r in requests) != 2)
    ):
        status = "fixture"
    return {
        "status": status or "ok",
        "functional_pass": not status,
        "collection_complete": not checks,
        "collection_issues": checks,
        "overhead_verified": False,
        "benchmark_scored": False,
        "measurement_eligible": False,
        "task_checked": bool(tools) and all(t["ok"] for t in tools),
    }


def write_lines(path, rows):
    path.write_bytes(b"".join(encode(r) + b"\n" for r in rows))


def seal(run, edge):
    root = run.folder
    resources = root / "instances" / run.h / "resources"
    trace = resources.parent / "trace"
    remote = root / "remote"
    for folder in (resources, trace, remote, root / "observer"):
        folder.mkdir(parents=True, exist_ok=True)
    if edge.get("run_id") and edge["run_id"] != run.id:
        raise ValueError("Wrong run identity")
    if run.failure:
        edge["error"] = run.failure
    fast, details = [], []
    try:
        fast = decode_fast(base64.b64decode(edge.pop("fast.bin", "")))
        details = list(decode_detail(base64.b64decode(edge.pop("detail.raw", ""))))
    except (ValueError, struct.error, KeyError, UnboundLocalError):
        edge["error"] = "decode"
    chain(run.requests, run.tools)
    result = dict(
        case=run.case,
        reference=run.case + "/" + run.id,
        run_id=run.id,
        **assess(run.plan, edge, run.requests, run.tools, fast, details),
    )
    write_lines(resources / "light.jsonl", fast)
    write_lines(
        resources / "processes.jsonl",
        [{k: v for k, v in row.items() if not k.startswith("/")} for row in details],
    )
    write_lines(
        root / "system.jsonl",
        [{k: v for k, v in row.items() if k.startswith("/") or k == "t_mono_ns"} for row in details],
    )
    write_lines(remote / "system.jsonl", run.system)
    write_lines(remote / "network.jsonl", run.network)
    if edge.get("control"):
        write_lines(root / "observer/control.jsonl", [edge["control"]])
    events = align(run.h, edge, fast)
    write_lines(trace / "events.jsonl", events)
    write_lines(
        resources / "seconds.jsonl", windows(fast, run.plan["collection"]["harness_interval_ms"], events)
    )
    write_lines(
        trace / "links.jsonl",
        [
            {
                k: t.get(k)
                for k in ("request_id", "tool_call_id", "invocation_id", "receipt", "feedback_request")
            }
            for t in run.tools
        ],
    )
    write_lines(root / "requests.jsonl", run.requests)
    write_lines(root / "tools.jsonl", run.tools)
    (root / "environment.json").write_bytes(encode({"edge": edge.get("node"), "server": run.server_node}))
    (root / "config.resolved.json").write_bytes(
        encode(
            {
                "plan_sha256": digest(encode(run.plan)),
                "mode": run.plan["mode"],
                "deployment": run.plan["deployment"],
                "case": run.plan["cases"][run.case],
                "scene": run.scene,
                "collection": run.plan["collection"],
                "model": run.plan["model"],
            }
        )
    )
    (root / "observer/meter.json").write_bytes(encode(edge))
    (root / "result.json").write_bytes(encode(result))
    secrets = [run.model, run.tool, run.fixture, run.host.key, run.host.provider[1]]
    files = {}
    for path in root.rglob("*"):
        if path.is_file():
            data = original = path.read_bytes()
            for token in secrets:
                if token:
                    data = data.replace(token.encode(), b"[redacted]")
            if data != original:
                path.write_bytes(data)
            files[str(path.relative_to(root))] = digest(data)
    (root / "manifest.json").write_bytes(encode({"layout_version": 6, "files": files, "run_id": run.id}))
    return result


def lines(path):
    return [json.loads(r) for r in path.read_bytes().splitlines()]


def check_run(path, plan, item):
    case, uid = item["case"], item["run_id"]
    result = {
        "case": case,
        "archive_ok": False,
        "functional_pass": False,
        "collection_complete": False,
        "status": "archive",
        "overhead_verified": False,
        "measurement_eligible": False,
    }
    try:
        if (
            not re.fullmatch("[0-9]{3}-[a-z0-9-]+", case)
            or not re.fullmatch("[0-9a-f]{32}", uid)
            or item["reference"] != case + "/" + uid
        ):
            return result
        root = path / case / uid
        manifest = json.loads((root / "manifest.json").read_bytes())
        if manifest["layout_version"] != 6 or manifest["run_id"] != uid:
            return result
        actual = {
            str(p.relative_to(root)): digest(p.read_bytes())
            for p in root.rglob("*")
            if p.is_file() and p != root / "manifest.json"
        }
        if manifest["files"] != actual or json.loads((root / "result.json").read_bytes()) != item:
            return result
        cfg = json.loads((root / "config.resolved.json").read_bytes())
        if cfg["plan_sha256"] != digest(encode(plan)) or cfg["case"] != plan["cases"][case]:
            return result
        edge = json.loads((root / "observer/meter.json").read_bytes())
        resources = root / "instances" / cfg["case"][0] / "resources"
        fast, details = lines(resources / "light.jsonl"), lines(resources / "processes.jsonl")
        req, tools = lines(root / "requests.jsonl"), lines(root / "tools.jsonl")
        for a, b in zip(details, lines(root / "system.jsonl"), strict=True):
            if a["t_mono_ns"] != b["t_mono_ns"]:
                return result
            a.update(b)
        if any(x["session_id"] != uid for x in req + tools):
            return result
        if len({t["receipt"] for t in tools}) != len(tools):
            return result
        if any(r.get("input") and r["input"]["model"] != plan["model"] for r in req):
            return result
        network = lines(root / "remote/network.jsonl")
        background = lines(root / "remote/system.jsonl")
        seconds = windows(fast, plan["collection"]["harness_interval_ms"], [])
        if plan.get("protocol_version"):
            if cfg["deployment"] != plan["deployment"] or cfg["mode"] != plan["mode"]:
                return result
            if plan["collection"]["server_metrics"] and req and len(background) < 2:
                return result
            if tools and not any(n["role"] == "tool" for n in network):
                return result
            if any(
                t["receipt"] not in str(r["input"]["messages"])
                for t in tools
                for r in req
                if r["request_id"] == t.get("feedback_request") and r.get("input")
            ):
                return result
            if edge.get("run_id", uid) != uid:
                return result
            if fast and any(
                a["t_mono_ns"] >= b["t_mono_ns"] or a["cpu_us"] > b["cpu_us"]
                for a, b in itertools.pairwise(fast)
            ):
                return result
        computed = assess(plan, edge, req, tools, fast, details)
        if any(item[k] != value for k, value in computed.items()):
            return result
        scope = edge.get("scope", {})
        end = scope.get("end", {})
        costs = [r["estimated_usd"] for r in req]
        return dict(
            item,
            archive_ok=True,
            verified=scope.get("verified", False),
            kernel_peak_bytes=end.get("memory.peak"),
            cpu_us=end.get("cpu.stat", {}).get("usage_usec"),
            samples=len(fast),
            requests=len(req),
            tools=len(tools),
            feedback=sum(bool(t["feedback_request"]) for t in tools),
            tokens=sum((r.get("usage") or {}).get("total_tokens", 0) for r in req),
            estimated_usd=sum(costs) if costs and None not in costs else None,
            known_usd=sum(c for c in costs if c is not None) if any(c is not None for c in costs) else None,
            **metrics(edge, fast, details, req, network, background, seconds),
        )
    except (KeyError, ValueError, TypeError, OSError, IndexError):
        return result


def report(path, args):
    plan = json.loads((path / "plan.json").read_bytes())
    rows = lines(path / "batch.jsonl")
    items = {r["case"]: r for r in rows}
    cases = [
        check_run(path, plan, items[c]) if c in items else {"case": c, "status": "missing"}
        for c in plan["cases"]
    ]
    count = len(cases)
    passed = sum(bool(c.get("functional_pass")) for c in cases)
    complete = sum(bool(c.get("collection_complete")) for c in cases)
    from itertools import product

    expected = set(product(HARNESSES, WORKLOADS, (1, 2, 3)))
    triples = list(map(tuple, plan["cases"].values()))
    coverage = {}
    for case in cases:
        h, w, n = plan["cases"][case["case"]]
        coverage.setdefault(h, {}).setdefault(w, {})[str(n)] = case["status"]
    statuses = Counter(c["status"] for c in cases)
    unique = len(set(triples)) == count and set(triples) <= expected
    if plan.get("selection"):
        unique &= expand(plan, plan["selection"])["cases"] == plan["cases"]
    ok = (
        unique
        and count > 0
        and count == plan["count"] == len(rows) == passed == len(items)
        and (not args.require_all or set(triples) == expected)
        and (
            not args.require_grid
            or {x[:2] for x in triples} == set(product(plan["harnesses"], plan["workloads"]))
        )
        and (not args.require_cgroup or all(c.get("verified") for c in cases))
    )
    return {
        "ok": ok,
        "expected": count,
        "started": len(set(items) & set(plan["cases"])),
        "mode": plan["mode"],
        "model": plan["model"],
        "deployment": plan["deployment"],
        "duplicate_index_rows": len(rows) - len(items),
        "extra_cases": sorted(set(items) - set(plan["cases"])),
        "attempts": sum(1 for _ in path.glob("*/*/manifest.json")),
        "verified_archives": sum(bool(c.get("archive_ok")) for c in cases),
        "requests": sum(c.get("requests", 0) for c in cases),
        "tools": sum(c.get("tools", 0) for c in cases),
        "feedback": sum(c.get("feedback", 0) for c in cases),
        "known_tokens": sum(c.get("tokens", 0) for c in cases),
        "usage_missing": sum(c.get("usage_missing", 0) for c in cases),
        "known_estimate_usd": sum(c.get("known_usd") or 0 for c in cases)
        if any(c.get("known_usd") is not None for c in cases)
        else None,
        "price_source": plan.get("price_source"),
        "coverage": coverage,
        "failures": [c["case"] for c in cases if c["status"] not in ("ok", "missing")],
        "not_started": [c["case"] for c in cases if c["status"] == "missing"],
        "measurement_eligible": 0,
        "functional_pass": passed,
        "collection_complete": complete,
        "overhead_verified": 0,
        "statuses": dict(statuses),
        "cases": cases,
    }


def metrics(edge, fast, details, req, network, system_rows, seconds):
    """Unknown values stay null. Never sum bytes across block-device layers."""
    from itertools import pairwise

    meter = edge.get("meter", {})
    scope = edge.get("scope", {})
    end = scope.get("end", {})
    observer = edge.get("observer", {}).get("end", {})
    spans = [b["t_mono_ns"] - a["t_mono_ns"] for a, b in pairwise(fast)]
    covered = sum(r["covered_ns"] for r in seconds)
    total = sum(r["memory_byte_ns"] for r in seconds)
    wall = meter.get("end_ns", 0) - meter.get("start_ns", 0)
    tools = [r for r in network if r["role"] == "tool"]
    processes = [p for row in details for p in row["processes"]]
    cpu = end.get("cpu.stat", {}).get("usage_usec")
    return {
        "sampled_peak_bytes": max((s["memory_bytes"] for s in fast), default=None),
        "time_weighted_bytes": total // covered if covered else None,
        "memory_covered_ns": covered,
        "pss_uss_observations": sum("pss_bytes" in p for p in processes),
        "native_event_count": len(edge.get("events", [])) + len(edge.get("default_events", [])),
        "model_rounds": len({r["turn_id"] for r in req}),
        "model_http_status": [r.get("status") for r in req],
        "first_content_latency_ns": [
            r["first_content_ns"] - r["start_ns"] if r.get("first_content_ns") else None for r in req
        ],
        "harness_wall_ns": wall or None,
        "mean_cores": cpu * 1000 / wall if cpu is not None and wall > 0 else None,
        "application_bytes_at_server": {
            name: {"rx": sum(r["request_bytes"] for r in rows), "tx": sum(r["response_bytes"] for r in rows)}
            for name, rows in (("model", req), ("tool", tools))
            if rows
        },
        "tool_http_requests": len(tools),
        "io_by_device": end.get("io.stat"),
        "observer_cpu_us": observer.get("cpu.stat", {}).get("usage_usec"),
        "observer_peak_bytes": observer.get("memory.peak"),
        "sampler_max_gap_ns": max(spans, default=None),
        "sampler_missed": meter.get("missed"),
        "sampler_dropped": meter.get("dropped"),
        "server_samples": len(system_rows),
        "usage_missing": sum(r.get("usage_source") == "missing" for r in req),
        "runtime": edge.get("runtime"),
    }
