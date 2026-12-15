"""Versioned, serial Docker exec evidence. No SDK imports."""

import base64
import math
import re


def check_steps(call):
    """Return a reason when a tool cannot be reproduced from the execution trace."""
    steps = call.get("exec_steps")
    if not isinstance(steps, list) or not steps:
        return "no_docker_steps"
    if len(steps) != call.get("docker_exec_expected", 1):
        return "step_count_mismatch"
    ids = [call["docker_exec_id"]] if call.get("docker_exec_id") else call.get("docker_exec_ids", [])
    if len(ids) != len(steps) or len(set(ids)) != len(steps):
        return "unverified_exec_identity"
    for step in steps:
        if not isinstance(step, dict):
            return "invalid_step"
        argv, env, cwd = step.get("argv"), step.get("env"), step.get("cwd")
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and "\0" not in x for x in argv):
            return "invalid_argv"
        if not isinstance(cwd, str) or not cwd.startswith("/") or "\0" in cwd:
            return "invalid_cwd"
        if not isinstance(env, dict) or not all(
            re.fullmatch("[a-zA-Z_][a-zA-Z0-9_]*", k) and isinstance(v, str) and "\0" not in v
            for k, v in env.items()
        ):
            return "invalid_environment"
        if (
            any("[REDACTED]" in s for s in (*argv, *env, *env.values(), cwd))
            or step.get("stdin_b64") == "[REDACTED]"
        ):
            return "redacted"
        if "timeout_s" in step and (
            type(step["timeout_s"]) not in (int, float)
            or not math.isfinite(step["timeout_s"])
            or not step["timeout_s"] > 0
        ):
            return "invalid_timeout"
        mode = step.get("output_mode")
        if mode not in ("split", "merged", "merged_text") or type(step.get("returncode")) is not int:
            return "missing_outcome"
        if step["returncode"] < 0:
            return "interrupted"
        if mode == "split" and "stdin_b64" not in step:
            return "missing_stdin"
        if step.get("stdin_b64") is not None:
            try:
                base64.b64decode(step["stdin_b64"], validate=True)
            except (TypeError, ValueError):
                return "invalid_stdin"
        for key in ("stdout", "stderr") if mode == "split" else ("output",):
            if (
                type(step.get(key + "_bytes")) is not int
                or step[key + "_bytes"] < 0
                or not re.fullmatch("[0-9a-f]{64}", str(step.get(key + "_sha256", "")))
            ):
                return "invalid_output_evidence"
    return None


def eligibility(calls, events):
    reasons = []
    if not calls:
        reasons.append("no_executions")
    last = None
    for call, event in zip(calls, events, strict=True):
        reason = check_steps(call)
        if reason:
            reasons.append(reason)
        if event.get("status") in ("timeout", "cancelled", "incomplete"):
            reasons.append("interrupted")
        if event["duration_ns"] is None or (last is not None and event["start_mono_ns"] < last):
            reasons.append("open_or_concurrent_execution")
        last = event["end_mono_ns"]
    return sorted(set(reasons))
