"""Decode A's counters only after upload. No arithmetic between machines."""

import base64
import io
import itertools
import json
import random
import re
import struct
from collections import Counter

from ..edge.gateway import encode
from .plan import verify_plan
from ..workloads.base import read
from .comparison import COMPARISON_FAILURES, normalize
from .media import archive_images, check_images, images
from .storage import commit_manifest
from .stream import has_image
from .timeline import lifecycle, session_window, windows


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
            for call in req.get("delivered_calls", req.get("calls", [])):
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
        feedback = next((r for r in requests if r["start_ns"] >= tool["end_ns"]
                         and tool["receipt"] in r["feedback"]), None)
        tool["feedback_request"] = feedback["request_id"] if feedback else None
        if len(matches) > 1 and feedback:
            # Parallel identical actions can finish in any order. Only the tool
            # message carrying this receipt can disambiguate their call IDs.
            ids = {
                msg.get("tool_call_id") for msg in (feedback.get("input") or {}).get("messages", [])
                if msg.get("role") == "tool" and tool["receipt"] in str(msg.get("content"))
            }
            matches = [pair for pair in matches if pair[1] in ids]
        if len(matches) == 1:
            tool["request_id"], tool["tool_call_id"] = matches[0]
            used.add(tool["tool_call_id"])


def feedback_kind(tool, requests, harness):
    """Only a receipt proves delivery. A matching notice explains an absent receipt."""
    if tool.get("feedback_request"):
        return "linked"
    if terminal_result(tool, requests):
        return "no_next_request"
    call = tool.get("tool_call_id")
    if harness == "picoclaw" and call:
        for req in requests:
            if req["start_ns"] < tool["end_ns"]:
                continue
            for message in (req.get("input") or {}).get("messages", []):
                if message.get("role") != "tool" or message.get("tool_call_id") != call:
                    continue
                text = message.get("content")
                if isinstance(text, str) and text.startswith("[MCP returned a large text result ("):
                    if "omitted from model context and saved as a " in text:
                        return "artifact_notice"
                    if "omitted from model context because artifact persistence failed." in text:
                        return "artifact_failed"
    return "missing"


def terminal_result(tool, requests):
    """A recorded last action needs no feedback if the agent made no further request."""
    if not (tool.get("tool_call_id") and tool.get("receipt") and tool.get("invocation_id")
            and tool.get("result_bytes") and ("observation" in tool or tool.get("error") or tool.get("fatal"))):
        return False
    observation = tool.get("observation")
    if isinstance(observation, dict) and "image" in observation:
        image = observation["image"]
        if not isinstance(image, dict) or not (image.get("data") or image.get("image_ref")):
            return False
    last = next((r for r in reversed(requests) if r.get("role") != "auxiliary"), None)
    return bool(last and last.get("request_id") == tool.get("request_id") and last.get("ok")
                and last.get("start_ns", 0) <= tool.get("start_ns", -1) <= tool.get("end_ns", -2))


PRE_MODEL_FAILURES = {"sdk_import", "mcp_discovery", "missing_workload", "mcp_connection",
                      "session_setup", "startup_timeout"}


def before_prompt(edge, requests, tools):
    meter = edge.get("meter", {})
    return (not requests and not tools and edge.get("native_failure") in PRE_MODEL_FAILURES
            and bool(meter.get("exit_code") or meter.get("driver_status")))


def failure_details(edge, requests, tools, status):
    meter = edge.get("meter", {})
    native = edge.get("native_failure")
    if status in ("idle_timeout", "idle_control_error"):
        return "runtime", status
    if status in COMPARISON_FAILURES:
        return "comparison", status
    if status == "agent_exit":
        return "harness", native or "agent_exit"
    if status == "timeout":
        return "runtime", "wall_timeout"
    if requests and not requests[-1].get("ok"):
        last = requests[-1]
        if last.get("status") == 400 and "reasoning_content" in last.get("diagnostic", ""):
            return "model", "missing_reasoning_content"
        if isinstance(last.get("status"), int) and last["status"] >= 400:
            return "model", f"http_{last['status']}"
        return "model", "request_failed"
    if before_prompt(edge, requests, tools):
        return ("mcp" if native in {"mcp_discovery", "missing_workload", "mcp_connection"}
                else "startup"), native
    if status.startswith(("launch:", "initialization:")):
        return tuple(status.split(":", 1))
    if edge.get("error") and not (native and status == "dialogue_interrupted"):
        return "runtime", status.split(":")[0]
    if meter.get("driver_status"):
        return "driver", native or "driver_exit"
    if not requests and not tools:
        return "before_first_request", native or "no_model_request"
    return "harness", native or "process_exit"


def assess(plan, edge, requests, tools, fast, details):
    scope, meter = edge.get("scope", {}), edge.get("meter", {})
    end = scope.get("end", {})
    checks = ["decode"] if edge.get("decode_error") else []
    if edge.get("server_sampling_error"):
        checks.append("server_sampling")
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
    # Only explicit pre-prompt failures prove that no model trace was expected.
    pre_model = before_prompt(edge, requests, tools)
    if not pre_model and (not requests or any(
        not r.get("input") or r["dropped_bytes"] or r.get("error") == "observer_failed"
        for r in requests
    )):
        checks.append("trace")
    # Legacy v7 batches recorded the old, stricter rule. Preserve their original review.
    allow_tail = plan.get("terminal_feedback", True)
    linked = all(t.get("tool_call_id") and (t.get("feedback_request") or
                                         (allow_tail and terminal_result(t, requests)))
                 for t in tools)
    if not linked:
        checks.append("feedback")
    if tools and plan["model_trace"].get("gateway_capture"):
        by_id = {r["request_id"]: r for r in requests}
        for tool in tools:
            if allow_tail and not tool.get("feedback_request") and terminal_result(tool, requests):
                continue
            observation = tool.get("observation")
            if isinstance(observation, dict) and isinstance(observation.get("image"), dict):
                feedback = by_id.get(tool.get("feedback_request"), {})
                if not has_image(feedback.get("input", {}).get("messages", []), tool["receipt"], archived=True):
                    checks.append("visual_feedback")
                    break
    status = edge.get("error")
    if not status and (meter.get("exit_code") != 0 or meter.get("driver_status") or meter.get("cancelled")):
        status = "execution"
    direct = plan["model_trace"]["route"] == "direct_fixture"
    if meter.get("idle_failure") and edge.get("native_failure") in ("idle_timeout", "idle_control_error"):
        status = edge["native_failure"]
    if meter.get("cancelled") == 14:
        status = "timeout"
    if (
        not status
        and not direct
        and (not requests or (not requests[-1]["ok"] and not requests[-1].get("dropped_bytes")))
    ):
        status = "model"
    return {
        "status": status or "ok",
        "execution_status": "failed" if status else "completed",
        "collection_complete": not checks,
        "collection_status": "incomplete" if checks else "complete",
        "collection_issues": checks,
        "overhead_verified": False,
        "measurement_eligible": False,
    }


def freeze_input(run, result):
    from .server import agent_trace

    answer = agent_trace(run.requests)["answer"]
    result["termination_reason"] = (
        getattr(run, "termination_reason", None)
        or (result["status"] if result["status"] != "ok" else None)
        or ("agent_answer" if answer else "agent_exit")
    )
    folder = run.folder / "workload"
    (folder / "native").mkdir(parents=True, exist_ok=True)
    final = run.final
    data = final.get("data", {})
    raw = encode(data)
    (folder / "native/input.json").write_bytes(raw)
    (folder / "task.json").write_bytes(encode(dict(run.scene, prompt=run.prompt, image=run.initial_image)))
    (folder / "episode.json").write_bytes(
        encode(
            dict(
                history=final.get("history", []),
                answer=answer,
                termination_reason=result["termination_reason"],
                start_ns=final.get("start_ns"),
                end_ns=final.get("end_ns"),
            )
        )
    )
    error = final.get("error")
    if result["execution_status"] != "completed" and not data.get("online"):
        error = "Execution interrupted: " + result["status"]
    if run.plan["calibration"]:
        error = "Calibration control"
    index = dict(
        schema_version=1,
        workload=run.w,
        task_id=run.n,
        run_id=run.id,
        batch_id=run.plan["batch_id"],
        case_id=run.case,
        mode="online" if run.scene["online"] else "offline",
        judge=data.get("judge", run.scene["judge"]),
        error=error,
        files=["native/input.json"],
        evaluator=run.plan["catalogs"][run.w]["entry"],
    )
    (folder / "evaluation-input.json").write_bytes(encode(index))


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
    if run.failure and not (run.failure == "agent_exit" and edge.get("error")):
        edge["error"] = run.failure
    fast, details = [], []
    try:
        fast = decode_fast(base64.b64decode(edge.pop("fast.bin", "")))
        details = list(decode_detail(base64.b64decode(edge.pop("detail.raw", ""))))
    except (ValueError, struct.error, KeyError, UnboundLocalError):
        edge["decode_error"] = True
    if edge.get("lifetime"):
        fast, details, outside, background = session_window(edge, fast, details)
        write_lines(resources / "between-sessions.jsonl", outside)
        write_lines(resources / "between-sessions-detail.jsonl", background)
    chain(run.requests, run.tools)
    result = dict(
        case=run.case,
        case_id=run.case,
        batch_id=run.plan["batch_id"],
        layout_version=7,
        task_id=run.n,
        workload=run.w,
        harness=run.h,
        split=run.scene["split"],
        requires_llm_judge=run.scene["judge"],
        task_set=run.plan["task_sets"][run.w],
        **run.plan["trials_by_case"][run.case],
        reference=run.case + "/" + run.id,
        run_id=run.id,
        **assess(run.plan, edge, run.requests, run.tools, fast, details),
    )
    result["lifecycle_mode"] = run.plan["lifecycle"]
    if life := edge.get("lifetime") or edge.get("attempt"):
        result.update({k: life[k] for k in ("process_id", "sequence", "restart")})
    if result["status"] != "ok":
        stage, reason = failure_details(edge, run.requests, run.tools, result["status"])
        if result["status"] == "timeout" and getattr(run, "timeout_stage", None):
            stage = run.timeout_stage
            reason = stage + "_timeout"
        result.update(failure_stage=stage, failure_reason=reason)
        if not run.requests and not run.tools:
            result["trace_status"] = ("not_started" if before_prompt(edge, run.requests, run.tools)
                                      else "unconfirmed")
        if edge.get("native_failure"):
            result["native_failure"] = edge["native_failure"]
    for tool in run.tools:
        tool["feedback_status"] = feedback_kind(tool, run.requests, run.h)
    if run.w == "alfworld-visual":
        result["png_count"] = archive_images(run)
    freeze_input(run, result)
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
    phases = lifecycle(edge, fast)
    if phases:
        (root / "observer/lifecycle.json").write_bytes(encode(phases))
    if edge.get("control"):
        write_lines(root / "observer/control.jsonl", [edge["control"]])
    write_lines(
        resources / "seconds.jsonl", windows(fast, run.plan["collection"]["harness_interval_ms"])
    )
    write_lines(
        trace / "links.jsonl",
        [
            {
                k: t.get(k)
                for k in ("request_id", "tool_call_id", "invocation_id", "receipt", "feedback_request", "feedback_status")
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
                "batch_id": run.plan["batch_id"],
                "mode": run.plan["mode"],
                "deployment": run.plan["deployment"],
                "lifecycle": run.plan["lifecycle"],
                "execution_timeout_s": run.plan.get("timeout_s"),
                "finalize_timeout_s": run.plan.get("finalize_timeout_s"),
                "routes": {k: run.plan["routes"][k] for k in ("control", "model", run.w)},
                "case": run.plan["cases"][run.case],
                "scene": run.scene,
                "collection": run.plan["collection"],
                "model": run.plan["model"],
                **({"comparison": run.plan["comparison"]} if "comparison" in run.plan else {}),
            }
        )
    )
    (root / "observer/meter.json").write_bytes(encode(edge))
    (root / "result.json").write_bytes(encode(result))
    secrets = [run.model, run.tool, run.fixture, run.host.key, run.host.provider[1]]
    files = []
    for path in root.rglob("*"):
        if path.is_file():
            if path.parent == root / "media" and path.suffix == ".png":
                files.append(str(path.relative_to(root)))
                continue  # Binary PNGs must never undergo text redaction.
            data = original = path.read_bytes()
            for token in secrets:
                if token:
                    data = data.replace(token.encode(), b"[redacted]")
            if data != original:
                path.write_bytes(data)
            files.append(str(path.relative_to(root)))
    manifest = dict(layout_version=7, batch_id=run.plan["batch_id"], files=files, run_id=run.id)
    commit_manifest(root, files, encode(manifest))
    return result


def lines(path):
    return [json.loads(r) for r in path.read_bytes().splitlines()]


def review_comparison(plan, requests, tools, initial):
    decision = 0
    for row in requests:
        body = row.get("input")
        if body is None:
            continue  # Missing traces are reported by assess(). Some calibration groups omit capture.
        if "comparison" in plan:
            expected = body.copy()
            normalize(expected, plan)
            if body != expected:
                raise ValueError("Controlled model settings drifted")
        if row["role"] == "auxiliary":
            continue
        if "comparison" in plan:
            if row["attempt"] == 1:
                decision += 1
            if row["decision"] != decision or decision > plan["comparison"]["max_tool_iterations"]:
                raise ValueError("Invalid decision sequence")
            if initial and decision > plan["comparison"]["alfworld_max_decisions"]:
                raise ValueError("ALFWorld decision limit exceeded")
        if initial:
            frame, receipt = initial, None
            for tool in tools:
                obs = tool.get("observation")
                if (tool["end_ns"] <= row["start_ns"] and isinstance(obs, dict) and obs.get("image")):
                    frame, receipt = obs["image"], tool["receipt"]
            refs = [img.get("image_ref") for img, _, _ in images(body["messages"])]
            if row["frame_receipt"] != receipt or refs != [frame["image_ref"]]:
                raise ValueError("Wrong visual observation")


def check_run(path, plan, item):
    case, uid = item["case"], item["run_id"]
    result = {
        "case": case,
        "archive_ok": False,
        "execution_status": "unknown",
        "run_id": uid,
        "collection_complete": False,
        "status": "archive",
        "overhead_verified": False,
        "measurement_eligible": False,
    }
    try:
        if (
            not re.fullmatch("[0-9]{6,}-[a-z0-9-]+", case)
            or not re.fullmatch("[0-9a-f]{32}", uid)
            or item["reference"] != case + "/" + uid
        ):
            return result
        root = path / case / uid
        if root.resolve() != path.resolve() / case / uid or any(p.is_symlink() for p in root.rglob("*")):
            return result
        manifest = read(root / "manifest.json")
        if (
            manifest["layout_version"] != 7
            or manifest["run_id"] != uid
            or manifest["batch_id"] != plan["batch_id"]
        ):
            return result
        actual = {
            str(p.relative_to(root))
            for p in root.rglob("*")
            if p.is_file() and p != root / "manifest.json"
        }
        if set(manifest["files"]) != actual or json.loads((root / "result.json").read_bytes()) != item:
            return result
        cfg = json.loads((root / "config.resolved.json").read_bytes())
        if cfg.get("comparison") != plan.get("comparison"):
            return result
        if cfg["batch_id"] != plan["batch_id"] or cfg["case"] != plan["cases"][case]:
            return result
        h, w, task = cfg["case"]
        if (
            h not in plan["harnesses"]
            or not re.fullmatch("[a-z0-9-]+", h)
            or cfg["scene"] != plan["scenes"][w + "/" + task]
        ):
            return result
        if (
            [item["harness"], item["workload"], item["task_id"]] != cfg["case"]
            or item["batch_id"] != plan["batch_id"]
            or item["case_id"] != case
            or any(item[k] != v for k, v in plan["trials_by_case"][case].items())
        ):
            return result
        edge = json.loads((root / "observer/meter.json").read_bytes())
        resources = root / "instances" / cfg["case"][0] / "resources"
        fast, details = lines(resources / "light.jsonl"), lines(resources / "processes.jsonl")
        req, tools = lines(root / "requests.jsonl"), lines(root / "tools.jsonl")
        if "png_count" in item:
            check_images(root, req, tools, item["png_count"])
        if "comparison" in plan or ("alfworld_observation" in plan and w == "alfworld-visual"):
            initial = read(root / "workload/task.json").get("image") if w == "alfworld-visual" else None
            if w == "alfworld-visual" and req and not initial:
                return result
            review_comparison(plan, req, tools, initial)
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
        seconds = windows(fast, plan["collection"]["harness_interval_ms"])
        if plan.get("protocol_version"):
            if cfg["deployment"] != plan["deployment"] or cfg["mode"] != plan["mode"]:
                return result
            if (plan["collection"]["server_metrics"] and req and len(background) < 2
                    and not edge.get("server_sampling_error")):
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
            if edge.get("lifetime") and (edge["lifetime"]["session_id"] != uid
                                         or edge["lifetime"]["process_id"] != item["process_id"]):
                return result
            if edge.get("run_id", uid) != uid:
                return result
            if fast and any(
                a["t_mono_ns"] >= b["t_mono_ns"] or a["cpu_us"] > b["cpu_us"]
                for a, b in itertools.pairwise(fast)
            ):
                return result
        computed = assess(dict(plan, terminal_feedback="termination_reason" in item), edge, req, tools, fast, details)
        if any(item[k] != value for k, value in computed.items()):
            return result
        if (root / "observer/lifecycle.json").exists() and read(root / "observer/lifecycle.json") != lifecycle(edge, fast):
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
            tool_failures=sum(not t.get("ok") for t in tools),
            tool_time_ns=sum(t["end_ns"] - t["start_ns"] for t in tools if t.get("end_ns") and t.get("start_ns")),
            model_time_ns=sum(r["end_ns"] - r["start_ns"] for r in req if r.get("end_ns")),
            memory_change_bytes=(end["memory.current"] - scope["start"]["memory.current"]
                                 if "memory.current" in end and "memory.current" in scope.get("start", {}) else None),
            feedback=sum(bool(t["feedback_request"]) for t in tools),
            feedback_statuses=dict(Counter(feedback_kind(t, req, h) for t in tools)),
            tokens=sum((r.get("usage") or {}).get("total_tokens", 0) for r in req),
            estimated_usd=sum(costs) if costs and None not in costs else None,
            known_usd=sum(c for c in costs if c is not None) if any(c is not None for c in costs) else None,
            **metrics(edge, fast, details, req, network, background, seconds),
        )
    except (KeyError, ValueError, TypeError, OSError, IndexError, AttributeError):
        return result


def real_judge_decision(mode, record):
    """A selected score must contain a decision. A configured judge alone is insufficient."""
    judge = record.get("judge")
    if (mode != "live" or not record["requires_llm_judge"] or not judge or judge.get("simulated")
            or record["evaluation_status"] != "completed" or not record.get("archive_ok")):
        return False
    metrics = record["native_metrics"]
    if record["workload"] == "simuhome":
        votes = metrics.get("judge") or []
        return len(votes) == 3 and all(v in ("A", "B") for v in votes)
    if record["workload"] == "tau2-bench":
        return bool(metrics.get("nl_assertions")) or any(
            str(check.get("justification", "")).startswith("[llm_judge]")
            for check in metrics.get("communicate_checks") or []
        )
    return False


def judge_review(report, path, args):
    """Keep batch validation intact. Sampling is read-only and uses the selected score per case."""
    from .evaluation import score_folder

    out = {k: report[k] for k in ("ok", "batch_id", "mode", "llm_judge_tasks", "llm_judge_cases",
                                  "llm_judge_decisions")}
    scores = score_folder(path, report, args.scores_root)
    rows = [r for r in report["cases"] if r["requires_llm_judge"]]
    if args.sample is not None:
        pool = [r for r in rows if r["llm_judge_decision"]]
        rows = random.Random(args.seed).sample(pool, min(len(pool), args.sample))
        out.update(sample_requested=args.sample, seed=args.seed)
    out["cases"] = []
    for row in rows:
        item = {k: row.get(k) for k in (
            "case", "workload", "task_id", "harness", "trial", "run_id", "evaluation_id",
            "execution_status", "evaluation_status", "requires_llm_judge", "llm_judge_decision", "judge",
        )}
        if row.get("archive_ok"):
            folder = path.resolve() / row["reference"] / "workload"
            item.update(task_file=str(folder / "task.json"), episode_file=str(folder / "episode.json"),
                        input_file=str(folder / "native/input.json"))
            if args.sample or args.details:
                item.update(prompt=read(folder / "task.json").get("prompt"),
                            answer=read(folder / "episode.json").get("answer"))
            if row.get("evaluation_id"):
                item["score_file"] = str(scores / row["run_id"] / row["evaluation_id"] / "report.json")
                if args.sample or args.details:
                    item["native_metrics"] = row["native_metrics"]
        out["cases"].append(item)
    out["returned"] = len(rows)
    return out


def report(path, args):
    from .evaluation import attach, score_folder, aggregates
    from .summary import summarize

    plan = read(path / "plan.json")
    verify_plan(plan)
    rows = lines(path / "batch.jsonl")
    items = {r["case"]: r for r in rows}
    folder = score_folder(path, plan, args.scores_root)
    cases, coverage = [], {}
    for case, (h, w, n) in plan["cases"].items():
        if case not in items:
            record = {"case": case, "status": "missing", "evaluation_status": "not_started"}
        else:
            record = check_run(path, plan, items[case])
            record["archive_status"] = "verified" if record["archive_ok"] else "invalid"
            if record["archive_ok"]:
                attach(path, folder, record, args.evaluation_group)
            else:
                record["evaluation_status"] = "blocked"
        # The frozen task criterion survives early termination, missing attempts and regrading.
        record.update(harness=h, workload=w, task_id=n, trial=plan["trials_by_case"][case]["trial"],
                      requires_llm_judge=plan["scenes"][w + "/" + n]["judge"])
        record["llm_judge_decision"] = real_judge_decision(plan["mode"], record)
        cases.append(record)
        coverage.setdefault(h, {}).setdefault(w, {})[case] = dict(
            task_id=n, status=record["status"], evaluation_status=record["evaluation_status"],
            requires_llm_judge=record["requires_llm_judge"], llm_judge_decision=record["llm_judge_decision"],
        )
    count = len(cases)
    complete = sum(bool(c.get("collection_complete")) for c in cases)
    passed = sum(c.get("execution_status") == "completed" for c in cases)
    statuses = Counter(c["status"] for c in cases)
    evaluations = Counter(c["evaluation_status"] for c in cases)
    full_grid = set(plan["selection"]["harness"]) == set(plan["harnesses"]) and set(
        plan["selection"]["workload"]
    ) == set(plan["workloads"])
    all_tasks = full_grid and all(
        stats["selected"] == stats["candidates"] for hw in plan["coverage"].values() for stats in hw.values()
    )
    unique_runs = len({r["run_id"] for r in rows}) == len(rows)
    ok = (
        unique_runs
        and count > 0
        and count == plan["count"] == passed == len(items)
        and (not args.require_grid or full_grid)
        and (not args.require_all or all_tasks)
        and (not args.require_cgroup or (
            complete == count and all(c.get("verified") and c.get("archive_ok") for c in cases)
        ))
    )
    return {
        "ok": ok,
        "batch_id": plan["batch_id"],
        "lifecycle": plan["lifecycle"],
        "performance": summarize(cases, plan["selection"]["harness"]),
        "expected": count,
        "started": len(set(items) & set(plan["cases"])),
        "mode": plan["mode"],
        "model": plan["model"],
        "deployment": plan["deployment"],
        "extra_cases": sorted(set(items) - set(plan["cases"])),
        "attempts": len(rows),
        "execution_completed": passed,
        "verified_archives": sum(bool(c.get("archive_ok")) for c in cases),
        "evaluation_statuses": dict(evaluations),
        "evaluation_completed": evaluations["completed"],
        "llm_judge_tasks": len({(c["workload"], c["task_id"]) for c in cases if c["requires_llm_judge"]}),
        "llm_judge_cases": sum(c["requires_llm_judge"] for c in cases),
        "llm_judge_decisions": sum(c["llm_judge_decision"] for c in cases),
        "simulated_judges": sum(bool(c.get("judge", {}).get("simulated")) for c in cases),
        "self_judged": sum(bool(c.get("judge", {}).get("self_judging")) for c in cases),
        "evaluation_errors": evaluations["failed"],
        "unsupported": evaluations["unsupported"],
        "evaluation_attempts": sum(len(r.get("evaluations", [])) for r in cases),
        "invalid_evaluations": sum(len(r.get("invalid_evaluations", [])) for r in cases),
        "blocked": evaluations["blocked"],
        "unscored": count - evaluations["completed"],
        "comparable": sum(
            c.get("execution_status") == "completed" and c["evaluation_status"] == "completed"
            and c.get("collection_complete", False)
            and not (c["workload"] == "alfworld-visual" and c.get("termination_reason") == "agent_exit")
            and not c.get("judge", {}).get("simulated", False) for c in cases
        ),
        "aggregates": aggregates(folder, cases),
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
    phases = lifecycle(edge, fast)
    # Report interrupted work separately. Never fabricate a task_done event.
    if (phases and meter.get("timeout_stage") == "task" and meter.get("task_submit")
            and not meter.get("task_done") and not edge.get("lifetime")):
        submit = meter["task_submit"]
        start_cpu = submit.get("cpu_us")
        memory = [p["memory_bytes"] for p in fast if p["t_mono_ns"] >= submit["t_mono_ns"]]
        if submit.get("memory_bytes") is not None:
            memory.append(submit["memory_bytes"])
        phases["phases"]["task_until_exit"] = dict(
            wall_ns=meter["end_ns"] - submit["t_mono_ns"],
            cpu_us=cpu - start_cpu if None not in (cpu, start_cpu) and cpu >= start_cpu else None,
            sampled_peak_bytes=max(memory, default=None),
        )
    return {
        "sampled_peak_bytes": max((s["memory_bytes"] for s in fast), default=None),
        "time_weighted_bytes": total // covered if covered else None,
        "memory_covered_ns": covered,
        "pss_uss_observations": sum("pss_bytes" in p for p in processes),
        "model_rounds": len({r["turn_id"] for r in req}),
        "model_http_status": [r.get("status") for r in req],
        "response_latency_ns": [r["end_ns"] - r["start_ns"] for r in req if r.get("end_ns")],
        "first_content_latency_ns": [
            r["first_content_ns"] - r["start_ns"] if r.get("first_content_ns") else None for r in req
        ],
        "harness_wall_ns": wall or None,
        "lifecycle": phases,
        "meter_cpu_ns": meter.get("meter_cpu_ns"),
        "mean_cores": cpu * 1000 / wall if cpu is not None and wall > 0 else None,
        "application_bytes_at_server": {
            name: {"rx": sum(r.get("received_bytes", r["request_bytes"]) for r in rows),
                   "tx": sum(r.get("delivered_bytes", r["response_bytes"]) for r in rows)}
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
