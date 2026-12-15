"""Replay verified exec steps in a new offline task container, without an SDK or model."""

import base64
import io
import json
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile

from agent_runtime_toolkits.collectors.boundaries import observer, request_snapshot
from agent_runtime_toolkits.runtimes.docker import container_id, docker


def measure(stream, prefix, text):
    stream.seek(0)
    digest = sha256()
    size = 0
    if text:
        stream = io.TextIOWrapper(stream, encoding="utf-8", errors="replace")
    while True:
        data = stream.read(65536)
        if not data:
            break
        if text:
            data = data.encode()
        size += len(data)
        digest.update(data)
    return {prefix + "_bytes": size, prefix + "_sha256": digest.hexdigest()}


def execute(container, step, deadline):
    mode = step["output_mode"]
    split = mode == "split"
    cmd = ["docker", "exec", "-w", step["cwd"]]
    for k, v in step["env"].items():
        cmd += ["-e", k + "=" + v]
    stdin = base64.b64decode(step.get("stdin_b64") or "", validate=True)
    if split or step.get("stdin_b64") is not None:
        cmd.append("-i")
    cmd.extend([container, *step["argv"]])
    with TemporaryFile() as out, TemporaryFile() as err:
        timeout = deadline - time.monotonic()
        result = subprocess.run(
            cmd,
            input=stdin,
            stdout=out,
            stderr=err if split else subprocess.STDOUT,
            timeout=min(timeout, step.get("timeout_s", timeout)),
        )
        observed = {"returncode": result.returncode}
        if split:
            observed.update(measure(out, "stdout", False), **measure(err, "stderr", False))
        else:
            observed.update(measure(out, "output", mode == "merged_text"))
    return observed


def snapshot(dispatch, side):
    start = time.monotonic_ns()
    dispatch[side] = request_snapshot()
    dispatch[side + "_wait_ns"] = time.monotonic_ns() - start


def replay(container, call, deadline, receipt):
    observer.turn, observer.request_id = call["turn_id"], call["request_id"]
    keys = dict(tool=call["tool"], tool_call_id=call["tool_call_id"])
    with observer.span("tool_dispatch", **keys) as dispatch:
        snapshot(dispatch, "before")
        with observer.span("tool_execute", **keys, source_event_id=call["event_id"]) as event:
            observed = []
            event["outputs"] = observed
            for index, step in enumerate(call["exec_steps"], 1):
                actual = execute(container, step, deadline)
                observed.append(actual)
                receipt["executions"] += 1
                diff = sorted(k for k, v in actual.items() if step[k] != v)
                if diff:
                    receipt.update(error="step_mismatch", event_id=call["event_id"], step=index, fields=diff)
                    dispatch["status"] = event["status"] = "mismatch"
                    break
            event["returncode"] = observed[-1]["returncode"]
            event["docker_exec_expected"] = len(observed)
            event["combined_output_bytes"] = sum(v for r in observed for k, v in r.items() if k.endswith("_bytes"))
        snapshot(dispatch, "after")
    with observer.span("format_observations") as detail:
        detail["observations"] = [
            dict(tool_call_id=call["tool_call_id"], observation_bytes=None, observation_bytes_reason="no_harness")
        ]
    if receipt["error"]:
        return False
    receipt["matched_calls"] += 1
    return True


def main(path):
    config = json.loads(path.read_bytes())
    receipt = dict(
        source=config["source"],
        matched_calls=0,
        executions=0,
        expected_calls=config["expected_calls"],
        error=None,
        upstream_requests=0,
        status="incomplete",
    )
    deadline = time.monotonic() + config["timeout"]
    try:
        with observer.span("container_start"):
            container = container_id(
                docker(
                    "run",
                    "-d",
                    *config["dockerArgs"],
                    "-w",
                    config["cwd"],
                    "--entrypoint",
                    "sleep",
                    config["image"],
                    str(config["timeout"] + 90),
                )
            )
        with observer.span("wait_for_sampler"):
            while not Path(config["ready"]).is_file():
                if time.monotonic() >= deadline:
                    raise TimeoutError
                time.sleep(0.025)
        with path.with_name("actions.jsonl").open("rb") as actions:
            for line in actions:
                if not replay(container, json.loads(line), deadline, receipt):
                    receipt["status"] = "mismatch"
                    return 1
        if receipt["matched_calls"] != receipt["expected_calls"]:
            raise ValueError("Incomplete replay")
        receipt["status"] = "matched"
        return 0
    except Exception as exc:
        receipt["error"] = type(exc).__name__
        return 1
    finally:
        path.with_name("tool-receipt.json").write_text(json.dumps(receipt))


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
