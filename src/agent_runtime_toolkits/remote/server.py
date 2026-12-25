"""Serial host controller, separate HTTP listeners and short-lived per-role capabilities."""

import json
import os
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from ..collectors.system import system_sample
from ..config import ConfigError
from ..edge.gateway import encode
from ..edge.runner import SCHEMA
from . import stream
from .calibration import configure
from .comparison import COMPARISON_FAILURES, verify_frame
from .display import progress_line
from .evidence import seal
from .resume import RESUMABLE, restore
from .evaluation import publish_online
from .plan import (
    CLEANUP_SECONDS, CONTROL_BUSY, MAX_BODY_BYTES, IDLE_TIMEOUT_SECONDS, RESULT_GRACE_SECONDS, UPLOAD_GRACE_SECONDS,
    FINALIZE_SECONDS, node, plan, preview_summary, provider, request, settings, selected,
)
from .scenes import Worker, freeze


STOP_WORKER = RESUMABLE | {"timeout", "idle_timeout", "dispatch_failed", "upload_failed"}
DATA_ERRORS = (KeyError, TypeError, ValueError, IndexError, AttributeError, ArithmeticError, RecursionError)


class Run:
    def __init__(self, host, case):
        self.host, self.case, self.plan = host, case, host.plan
        self.termination_reason = None
        self.prompt = self.initial_image = None
        self.current_frame = self.frame_receipt = None
        self.id = uuid4().hex
        self.h, self.w, self.n = self.plan["cases"][case]
        self.folder = host.path / case / self.id
        self.folder.mkdir(parents=True)
        self.model, self.tool, self.fixture = [secrets.token_hex(32) for _ in range(3)]
        self.mutex = threading.RLock()
        self.last_progress = time.monotonic()
        self.server_node = node()
        self.done = threading.Event()
        self.connection = self.monitor = self.failure = None
        self.sampling_error = False
        self.worker = self.upstream = self.timeout_stage = None
        self.requests, self.tools, self.system, self.network = [], [], [], []
        self.final = {"error": "session result unavailable"}
        self.session_url = host.local(self.w) + "/v1/sessions"
        self.scene = self.plan["scenes"][f"{self.w}/{self.n}"]
        self.upload_timeout = FINALIZE_SECONDS + UPLOAD_GRACE_SECONDS

    def idle_remaining(self):
        return max(0, IDLE_TIMEOUT_SECONDS - (time.monotonic() - self.last_progress))

    def sample(self):
        period = self.plan["collection"]["server_interval_ms"] / 1000
        rows = self.system
        final = False
        while True:
            try:
                rows.append(system_sample())
            except Exception:
                self.sampling_error = True
            if final:
                return
            final = self.done.wait(period)

    def open(self):
        if self.plan["collection"]["server_metrics"]:
            self.monitor = threading.Thread(target=self.sample, daemon=True)
            self.monitor.start()
        lease = request(
            self.session_url,
            "POST",
            {"id": self.id, "index": self.n, "capability": self.tool},
            self.host.service_key,
            timeout=165,
        )
        self.termination_reason = lease.get("termination_reason")
        self.description = lease["description"]
        self.action = lease["fixture"]
        self.prompt = lease["prompt"]
        self.initial_image = lease["image"]
        direct = self.plan["model_trace"]["route"] == "direct_fixture"
        profile = self.host.cfg["models"][self.plan["profile"]]
        url = profile["fixture_url" if direct else "gateway_url"].removesuffix("/v1")
        cfg = {
            "model": self.plan["model"],
            "prompt": lease["prompt"],
            "image": lease["image"],
            "url": url + "/" + (self.fixture if direct else self.model),
            "tool_url": self.plan["routes"][self.w] + "/" + self.tool,
        }
        if "comparison" in self.plan:
            cfg["comparison"] = self.plan["comparison"]
        if self.w == "alfworld-visual":
            if (not isinstance(self.initial_image, dict) or self.initial_image.get("mimeType") != "image/png"
                    or not self.initial_image.get("data")):
                raise ConfigError("ALFWorld requires a PNG observation")
            cfg["current_frame"] = True
            self.current_frame = self.initial_image
            self.frame_receipt = None
        if self.h in ("pi", "picoclaw", "openhands", "oh-my-pi"):
            cfg["provider_protocol"] = self.plan.get("provider_protocol", "openai")
        if self.h == "zeroclaw" and "zeroclaw_context_window" in self.plan:
            cfg["context_window"] = self.plan["zeroclaw_context_window"]
        if self.h == "dsh":
            cfg["dsh"] = self.plan["dsh"]
        self.last_progress = time.monotonic() + self.plan.get("idle_seconds", 0)
        return {"case": self.case, "run_id": self.id, "harness": self.h, "cfg": cfg}

    def close(self):
        self.done.set()
        if self.monitor:
            self.monitor.join(timeout=2)
            if self.monitor.is_alive():
                self.sampling_error = True
                self.system = self.system.copy()
        if self.connection:
            self.connection.close()
        url = self.session_url + "/" + self.id
        if self.failure and self.failure.startswith("initialization:"):
            # No episode to finalize. Keep cleanup within the dispatch deadline.
            try:
                request(url, "DELETE", key=self.host.service_key, timeout=5)
            except (ConfigError, OSError):
                pass
            return
        try:
            trace = agent_trace(self.requests)
            timeout = FINALIZE_SECONDS + RESULT_GRACE_SECONDS
            result = request(url + "/result", "POST", trace, self.host.service_key, timeout=timeout)
            self.tools = result["tools"]
            self.network.extend(result["network"])
            self.final = result["final"]
            if result.get("timed_out"):
                self.failure, self.timeout_stage = "timeout", "finalize"
            elif result.get("worker_failed"):
                self.failure = self.failure or "session_result"
            if (self.w == "tau2-bench" and not self.plan["calibration"] and not self.termination_reason
                    and self.requests and self.requests[-1].get("ok")):
                self.failure = self.failure or "agent_exit"
            if any(t.get("fatal") for t in self.tools):
                self.failure = self.failure or "environment"
            elif (self.w == "alfworld-visual" and not self.plan["calibration"]
                  and not self.termination_reason and trace["turns"] and trace["turns"][-1]["tool_calls"]
                  and not trace["answer"] and self.requests[-1].get("ok")):
                self.failure = self.failure or "agent_exit"
        except (ConfigError, OSError):
            self.failure = self.failure or "session_result"
        finally:
            try:
                request(url, "DELETE", key=self.host.service_key, timeout=CLEANUP_SECONDS)
            except (ConfigError, OSError):
                self.failure = self.failure or "session_cleanup"
        for row in self.requests:
            if "input" in row and row.get("role") != "auxiliary":
                messages = str(row["input"]["messages"])
                row["feedback"] = [t["receipt"] for t in self.tools if t["receipt"] in messages]


def agent_trace(requests):
    """Only terminal assistant output or a Harness finish tool is an answer."""
    turns, answer = [], None
    for row in requests:
        if row.get("role") == "auxiliary":
            continue
        usage = row.get("usage") or {}
        calls = row.get("delivered_calls", row.get("calls", []))
        turns.append(
            dict(
                text=row.get("text", ""),
                tool_calls=calls,
                request_id=row["request_id"],
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
                duration_ms=(row["end_ns"] - row["start_ns"]) / 1e6 if row.get("end_ns") else None,
            )
        )
        answer = None
        if not row.get("ok") or row.get("dropped_bytes"):
            continue
        if not calls and row.get("finish_reason") == "stop":
            answer = row.get("text")
        for call in calls:
            if call["name"].lower() == "finish":
                try:
                    answer = json.loads(call["arguments"]).get("message")
                except (ValueError, AttributeError):
                    pass
    return dict(answer=answer, turns=turns)


class Session:
    def __init__(self, host, role, body):
        self.id = body["id"]
        self.tool = body["capability"]
        self.tools, self.network, self.seen = [], [], {}
        self.host = host
        self.visual = role == "alfworld-visual"
        self.reusable = False
        index = body["index"]
        scene = host.plan["scenes"][f"{role}/{index}"]
        self.run = run = host.run
        context = dict(
            scene=scene,
            run_id=self.id,
            harness=run.h,
            model=host.plan["model"],
            model_mode=host.plan["mode"],
            **host.plan["trials_by_case"][run.case],
        )
        source = Path(host.plan["catalogs"][role]["source"])
        warm = self.visual and host.plan["lifecycle"] == "resident" and host.simulator is not None
        if warm:
            self.worker, self.tmp = host.simulator
            host.simulator = None
            if self.worker.process.poll() is not None:
                self.close()
                warm = False
        started = time.monotonic_ns()
        if warm:
            try:
                self.worker.open(context)
            except BaseException:
                self.close()
                raise
        else:
            self.tmp = tempfile.TemporaryDirectory()
            try:
                self.worker = Worker(
                    role, Path(self.tmp.name), source, context, host.server.get("shader_cache")
                )
            except BaseException:
                self.tmp.cleanup()
                raise
        run.worker = self.worker
        if self.visual:
            run.simulator = dict(reused=warm, worker_pid=self.worker.process.pid,
                                 prepare_ns=time.monotonic_ns() - started)
        desc = self.worker.spec["description"]
        self.spec = {"name": "workload", "description": desc, "inputSchema": SCHEMA}

    def close(self):
        if (self.visual and self.run.plan["lifecycle"] == "resident" and self.reusable
                and not self.run.failure and not any(t.get("fatal") for t in self.tools)):
            self.worker.spec = None
            self.host.simulator = self.worker, self.tmp
        else:
            try:
                self.worker.close()
            finally:
                self.tmp.cleanup()

    def call(self, body, stable_id):
        action = body["action"]
        if not isinstance(action, str):
            raise ValueError("Require action string")
        if stable_id is not None and stable_id in self.seen:
            previous, response = self.seen[stable_id]
            if previous != action:
                raise ValueError("Conflicting invocation ID")
            return response
        if getattr(self.run, "termination_reason", None) in COMPARISON_FAILURES:
            return dict(ok=False, done=True, error="Controlled episode ended",
                        termination_reason=self.run.termination_reason)
        if self.tools and self.tools[-1].get("done"):
            return dict(ok=False, done=True, error="Episode already ended",
                        termination_reason=self.run.termination_reason)
        self.run.last_progress = time.monotonic()
        started = time.monotonic_ns()
        try:
            result = self.worker.exchange(op="step", action=action)
            if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                raise ValueError("Invalid worker response")
        except TimeoutError:
            self.run.failure, self.run.timeout_stage = "timeout", "tool"
            result = dict(ok=False, fatal="timeout", error="Tool timeout")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            self.run.failure = self.run.failure or "environment"
            result = dict(ok=False, fatal=type(exc).__name__, error="Workload worker failed")
        # A dead worker cannot stamp its reply. Use the host RPC window in that case.
        if "start_ns" not in result or "end_ns" not in result:
            result.update(start_ns=started, end_ns=time.monotonic_ns(), timing_source="host_rpc")
        self.run.last_progress = time.monotonic()
        if result.get("done") or result.get("fatal"):
            result["done"] = True
            self.run.termination_reason = result.setdefault(
                "termination_reason", "environment_error" if result.get("fatal") else "environment"
            )
        receipt = uuid4().hex
        data = dict(receipt=receipt, **result)
        if isinstance(getattr(self.run, "current_frame", None), dict):
            data["frame_step"] = len(self.tools) + 1
        self.tools.append(
            dict(
                **data,
                action=action,
                invocation_id=uuid4().hex,
                session_id=self.id,
                native_id=body.get("id"),
                argument_bytes=len(encode(body)),
                result_bytes=len(encode(data)),
            )
        )
        if isinstance(getattr(self.run, "current_frame", None), dict) and not result.get("done"):
            observation = result.get("observation")
            if isinstance(observation, dict) and observation.get("image"):
                self.run.current_frame = observation["image"]
                self.run.frame_receipt = receipt
        if stable_id is not None:
            self.seen[stable_id] = (action, data)
        return data

    def mcp(self, body):
        method, params = body["method"], body.get("params", {})
        if "id" not in body:
            return {}, 202
        reply = {"jsonrpc": "2.0", "id": body["id"]}
        if method == "initialize":
            reply["result"] = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "edge", "version": "7"},
            }
        elif method == "tools/list":
            reply["result"] = {"tools": [self.spec]}
        elif method == "tools/call" and params["name"] == "workload":
            result = self.call(params["arguments"], ("mcp", body["id"]))
            # Keep the original observation for scoring and retries. MCP images
            # are separate content blocks, never base64 embedded in model text.
            visible = result.copy()
            observation = visible.get("observation")
            image = observation.get("image") if isinstance(observation, dict) else None
            if isinstance(image, dict) and image.get("type") == "image":
                visible["observation"] = observation.copy()
                del visible["observation"]["image"]
            else:
                image = None
            step = visible.pop("frame_step", None)
            content = [{"type": "text", "text": json.dumps(visible)}]
            if image:
                content.append(image)
            reply["result"] = {"content": content, "isError": not result["ok"]}
            if image and step is not None:
                reply["result"]["_meta"] = {"frame_step": step}
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        return reply, 200


class Host:
    def __init__(self, args):
        self.cfg = cfg = settings(args, server=True)
        self.server = cfg["deployment"]["server"]
        self.provider = provider(cfg, args.env_file)
        model, _ = self.provider
        self.base = dict(
            cfg["base"],
            model=model.name if model else "gpt-4o",
            price_source=model.price_source if model else None,
        )
        if model:
            profile = cfg["models"][self.base["profile"]]
            self.base["provider_env"] = {
                k: profile[k] for k in ("name_env", "protocol_env", "base_url_env", "key_selector_env") if k in profile
            }
            self.base["provider_url"] = model.base_url
            self.base["provider_protocol"] = model.protocol
        self.key = cfg["control_key"]
        self.service_key = secrets.token_hex(32)
        self.ports = {
            **{k: self.server[k + "_port"] for k in ("control", "model", "fixture")},
            **{w: self.server["ports"][w] for w in self.base["workloads"]},
        }
        self.run = self.batch = None
        self.paused = self.any_success = False
        self.lock = threading.Lock()
        self.last_dispatch = None
        self.uploads = {}
        self.completed_dispatch = None
        self.simulator = None

    def close_simulator(self):
        if self.simulator:
            worker, tmp = self.simulator
            self.simulator = None
            try:
                try:
                    worker.close()
                finally:
                    tmp.cleanup()
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print("Simulator cleanup failed", type(exc).__name__, flush=True)

    def local(self, role):
        bind = self.server["bind_address"]
        return f"http://{'127.0.0.1' if bind == '0.0.0.0' else bind}:{self.ports[role]}"

    def start(self, body, *, continuation=False):
        if body["base"] != self.cfg["base"]:
            raise ConfigError("Plan mismatch")
        if not body["preview"] and (self.run or self.paused or (self.batch and not continuation)):
            raise ConfigError("Busy or paused")
        workloads = selected(body.get("workload") or "all", self.base["workloads"])
        tasks = self.base["tasks"].copy()
        requested = body.get("task")
        if requested not in (None, "all", ["all"]):
            for name in workloads:
                allowed = tasks[name]
                tasks[name] = requested if allowed in ("all", ["all"]) else selected(requested, allowed)
        base = freeze(Path(self.server["workload_root"]).resolve(), dict(self.base, tasks=tasks), workloads,
                      {"preview": body["preview"]})
        model = self.provider[0]
        frozen = plan(
            configure(base, body.get("control_group")), body,
            model_protocol=model.protocol if model else "openai",
        )
        if body["preview"]:
            return preview_summary(frozen)
        if frozen["blocked"]:
            raise ConfigError("Plan has missing or unsupported cases. Inspect --plan-only")
        label = body["label"]
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}", label):
            raise ConfigError("Invalid output label")
        path = Path(self.server["output_root"]) / label
        limit = body.get("limit")
        if limit is not None and (type(limit) is not int or limit < 1):
            raise ConfigError("--limit must be positive")
        if self.batch and self.path != path:
            raise ConfigError("Another batch is active")
        if not continuation and path.exists() and not body.get("resume"):
            raise ConfigError("Existing batch requires a current edge client")
        retry = body.get("retry_failed", False) or frozen["mode"] == "fixed_sse"
        existing = body.get("resume", False) or body.get("retry_failed", False)
        history, rows = restore(path, frozen, existing, retry)
        self.close_simulator()
        self.history = history
        self.path, self.plan, self.rows = path, frozen, rows
        # Never let an old edge process consume a new invocation's allowance.
        self.batch = uuid4().hex if continuation else frozen["batch_id"]
        queue = [case for case in frozen["cases"] if case not in rows][:limit]
        self.group_ends = {case for i, case in enumerate(queue)
                           if i + 1 == len(queue) or frozen["cases"][case][:2] != frozen["cases"][queue[i + 1]][:2]}
        self.last_dispatch = None
        self.remaining = iter(queue)
        invalid = [case for case, row in rows.items() if row["status"] == "invalid_archive"]
        return dict(batch_id=frozen["batch_id"], session_id=self.batch, scheduled=len(queue),
                    invalid_archives=invalid,
                    count=frozen["count"], **self.progress())

    def progress(self):
        completed = sum(r["execution_status"] == "completed" for r in self.rows.values())
        return dict(completed=completed, failed=len(self.rows) - completed,
                    pending=self.plan["count"] - len(self.rows))

    def finish(self, evidence):
        run = self.run
        # Stop outstanding streams before waiting for the model lock.
        run.done.set()
        error = evidence.get("error") or evidence.get("native_failure")
        if error in ("interrupted", "timeout", "idle_timeout", "upload_failed"):
            run.failure = error
            run.timeout_stage = evidence.get("timeout_stage", "task")
        if run.failure in STOP_WORKER and run.worker:
            try:
                run.worker.expire()
            except OSError as exc:
                print("Worker termination failed", run.id, type(exc).__name__, flush=True)
        for sock in (run.upstream, getattr(run.connection, "sock", None)):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        with run.mutex:
            try:
                run.close()
            except (*DATA_ERRORS, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                run.failure = run.failure or "session_cleanup:" + type(exc).__name__
            if run.sampling_error:
                evidence["server_sampling_error"] = True
            try:
                result = seal(run, evidence)
            except DATA_ERRORS as exc:
                # Never turn a disk or fsync failure into a successful acknowledgment.
                # Only discard partial output from this new, still unsealed attempt.
                if (run.folder / "manifest.json").exists():
                    raise
                with tempfile.TemporaryDirectory(dir=run.folder.parent) as scratch:
                    run.folder.rename(Path(scratch) / "partial")
                    run.folder.mkdir()
                if run.failure not in RESUMABLE:
                    run.failure = "archive_data:" + type(exc).__name__
                run.requests, run.tools, run.network = [], [], []
                run.initial_image, run.prompt = None, None
                run.final = {"error": "Invalid run data"}
                result = seal(run, {"run_id": run.id, "decode_error": True})
            if result["execution_status"] != "completed":
                self.close_simulator()
            if run.scene["online"]:
                try:
                    publish_online(self.path, run.plan, result)
                except (*DATA_ERRORS, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    print("Online publication failed", run.id, type(exc).__name__, flush=True)
            self.rows[run.case] = result
            self.history.append(result)
            with (self.path / "batch.jsonl").open("ab") as log:
                log.write(encode(result) + b"\n")
                log.flush()
                os.fsync(log.fileno())
            print(self.path.name, progress_line(result), flush=True)
            self.run = None
            self.last_dispatch = None
            if result["status"] == "interrupted":
                self.batch = None
            if evidence:
                self.uploads[run.id] = result
            return result

    def fail_lease(self, reason):
        # A disconnected client may return either with the original /next
        # token or with evidence. Both must see the same sealed failure.
        dispatch = self.last_dispatch
        self.run.failure = reason
        result = self.finish({"run_id": self.run.id, "error": reason})
        if dispatch:
            token, item = dispatch
            self.last_dispatch = (token, dict(position=item["position"], total=item["total"], failed=result))

    def control(self, handler, raw):
        path = handler.path
        if handler.command == "POST" and path == "/v1/batches/continue":
            return self.start(json.loads(raw), continuation=True)
        if handler.command == "POST" and path == "/v1/batches":
            return self.start(json.loads(raw))
        if handler.command == "POST" and path.endswith(("/next", "/recover")):
            body = json.loads(raw or b"{}") or {}
            recover = path.endswith("/recover")
            if recover:
                path = path.removesuffix("/recover") + "/next"
                if uid := body.get("run_id"):
                    if uid in self.uploads:
                        return self.uploads[uid]
                    if (not self.batch or path != f"/v1/batches/{self.batch}/next"
                            or not self.run or uid != self.run.id or self.run.done.is_set()):
                        raise ConfigError("Cannot recover an unconfirmed upload for this session")
                    return self.finish(dict(run_id=uid, error=body["error"], decode_error=True))
                if not body.get("dispatch_id"):
                    raise ConfigError("Missing dispatch identity")
            token = body.get("dispatch_id")
            if token and self.completed_dispatch and self.completed_dispatch[:2] == (path, token):
                return self.completed_dispatch[2]
            if not self.batch or path != f"/v1/batches/{self.batch}/next":
                raise ConfigError("Inactive batch session")
            if token and self.last_dispatch and self.last_dispatch[0] == token:
                if recover and self.run:
                    self.fail_lease("dispatch_failed")
                return self.last_dispatch[1]
            if self.run:
                raise ConfigError("Already leased")
            for case in self.remaining:
                if case not in self.rows and not self.paused:
                    progress = dict(position=int(case.split("-", 1)[0]), total=self.plan["count"],
                                    lifecycle=self.plan["lifecycle"], group_end=case in self.group_ends,
                                    workload=self.plan["cases"][case][1])
                    self.run = Run(self, case)
                    try:
                        result = dict(self.run.open(), upload_timeout_s=self.run.upload_timeout, **progress)
                    except (*DATA_ERRORS, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                        self.run.failure = "initialization:" + type(exc).__name__
                        result = {"failed": self.finish({}), **progress}
                    self.last_dispatch = (token, result) if token else None
                    return result
            self.batch = None
            self.close_simulator()
            result = {
                "complete": True,
                **self.progress(),
                "paused": self.paused,
                "ok": not self.paused
                and all(r["execution_status"] == "completed" for r in self.rows.values()),
            }
            self.completed_dispatch = (path, token, result)
            return result
        if handler.command == "POST" and self.run and path == f"/v1/runs/{self.run.id}/idle":
            return {"remaining": self.run.idle_remaining()}
        match = re.fullmatch(r"/v1/runs/([a-f0-9]{32})/evidence", path)
        if handler.command == "PUT" and match:
            uid = match[1]
            if uid in self.uploads:
                return self.uploads[uid]
            if self.run and uid == self.run.id:
                if self.run.done.is_set():
                    raise ConfigError("Archive not acknowledged. Inspect storage and restart the server")
                evidence = json.loads(raw)
                if evidence["run_id"] != uid:
                    raise ValueError("Wrong run")
                self.run.network.append(
                    {"role": "control", "start_ns": handler.started, "request_bytes": len(raw)}
                )
                return self.finish(evidence)
        raise ValueError("Unknown request")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, value, status=200, kind="application/json"):
        raw = value if isinstance(value, bytes) else encode(value)
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        return len(raw)

    def authorized(self, key):
        return secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer " + key)

    def workload(self, raw):
        server = self.server
        role, host, session = server.role, server.host, server.session
        if self.path.startswith("/v1/sessions"):
            if not self.authorized(host.service_key):
                return self.reply({}, 403)
            if self.command == "POST" and self.path == "/v1/sessions":
                body = json.loads(raw)
                if not host.run or body["id"] != host.run.id or host.run.done.is_set():
                    return self.reply({}, 410)
                if session:
                    if not session.run.done.is_set():
                        return self.reply({}, 409)
                    # A timed-out DELETE must not poison subsequent leases.
                    server.session = None
                    session.reusable = False
                    try:
                        session.close()
                    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                        print("Stale session cleanup failed", session.id, type(exc).__name__, flush=True)
                session = server.session = Session(host, role, body)
                return self.reply({"id": session.id, "spec": session.spec, **session.worker.spec})
            if self.command == "DELETE":
                if session and self.path == "/v1/sessions/" + session.id:
                    server.session = None
                    session.close()
                return self.reply({})
            if session and self.command == "POST" and self.path == "/v1/sessions/" + session.id + "/result":
                worker_failed = timed_out = False
                try:
                    if session.run.failure in STOP_WORKER:
                        final = {"error": session.run.failure}
                    else:
                        final = session.worker.exchange(op="finalize", trace=json.loads(raw))
                        worker_failed = "error" in final
                    session.reusable = "data" in final
                    if session.visual and session.reusable:
                        final["data"]["simulator"] = session.run.simulator
                except TimeoutError:
                    timed_out = True
                    final = {"error": "timeout"}
                except (ValueError, OSError, RuntimeError):
                    worker_failed = True
                    final = {"error": "worker finalization failed"}
                return self.reply({"tools": session.tools, "network": session.network, "final": final,
                                   "worker_failed": worker_failed, "timed_out": timed_out})
            return self.reply({}, 404)
        if (
            self.command != "POST"
            or not session
            or session.run.done.is_set()
            or self.path not in (f"/{session.tool}/mcp", f"/{session.tool}/v1/tools/call")
        ):
            return self.reply({}, 404)
        body = json.loads(raw)
        if self.path.endswith("/mcp"):
            value, status = session.mcp(body)
        else:
            value, status = session.call(body, body.get("id") or self.headers.get("Idempotency-Key")), 200
        try:
            count = self.reply(value, status)
        except OSError:
            session.network.append(dict(role="tool", status="disconnected", request_bytes=len(raw), response_bytes=0,
                                        start_ns=self.started, end_ns=time.monotonic_ns()))
            raise
        session.network.append(
            {
                "role": "tool",
                "operation": body.get("method", "call"),
                "status": status,
                "request_bytes": len(raw),
                "response_bytes": count,
                "start_ns": self.started,
                "end_ns": time.monotonic_ns(),
            }
        )

    def do_GET(self):
        if self.path.startswith("/v1/sessions"):
            return self.do_POST()
        if self.path in ("/healthz", "/v1/capabilities"):
            host, role = self.server.host, self.server.role
            return self.reply(
                {
                    "version": 7,
                    "role": role,
                    "mode": host.base["mode"],
                    "tasks": host.base["tasks"].get(role),
                    "schema": SCHEMA,
                }
            )
        self.reply({}, 405)

    def do_POST(self):
        self.started = time.monotonic_ns()
        host, role = self.server.host, self.server.role
        try:
            size = int(self.headers.get("Content-Length", "-1"))
            if not 0 <= size <= MAX_BODY_BYTES:
                self.close_connection = True
                return self.reply({}, 413)
            self.connection.settimeout(CLEANUP_SECONDS)
            raw = self.rfile.read(size)
            if role in host.base["workloads"]:
                with self.server.session_lock:
                    return self.workload(raw)
            if role == "control":
                if not self.authorized(host.key):
                    return self.reply({}, 403)
                # A retry after a lost connection can arrive during the original
                # seal. Wait for its cached acknowledgment under the same lock.
                run = host.run
                duplicate = (self.command == "PUT" and run and run.done.is_set()
                             and self.path == f"/v1/runs/{run.id}/evidence")
                wait = run.upload_timeout - 5 if duplicate else 1
                if host.batch and self.path == f"/v1/batches/{host.batch}/next" and b'"dispatch_id"' in raw:
                    wait = 170  # A retry may arrive while its original /next is opening a worker.
                if not host.lock.acquire(timeout=wait):
                    return self.reply(CONTROL_BUSY, 409)
                try:
                    result = host.control(self, raw)
                    try:
                        return self.reply(result)
                    except OSError:
                        if ((host.last_dispatch and host.last_dispatch[1] is result)
                                or (host.completed_dispatch and host.completed_dispatch[2] is result)):
                            self.close_connection = True
                            return  # The client can reclaim this exact response by dispatch_id.
                        # A lost dispatch has no client to return its lease.
                        if "failed" in result or "batch_id" in result or "cfg" in result:
                            if host.run:
                                host.run.failure = "dispatch_disconnected"
                                host.finish({})
                            host.batch = None
                        self.close_connection = True
                finally:
                    host.lock.release()
                return
            run = host.run
            if not run or run.done.is_set() or self.command != "POST":
                return self.reply({}, 404)
            body = json.loads(raw)
            if (
                role == "fixture"
                and not host.provider[0]
                and self.path == f"/{run.fixture}/v1/chat/completions"
            ):
                if (run.plan["model_trace"]["route"] == "direct_fixture" and run.current_frame
                        and not run.termination_reason and not stream.auxiliary(run, body)
                        and not verify_frame(body, run.current_frame, run.frame_receipt)):
                    run.failure = run.termination_reason = "visual_mismatch"
                    return stream.local_stop(self, run, body)
                return stream.fixture(self, run, body)
            with run.mutex:
                if run.done.is_set():
                    return self.reply({}, 410)
                if role == "model" and self.path == f"/{run.model}/v1/chat/completions":
                    return stream.relay(self, run, raw, body)
            self.reply({}, 404)
        except (
            ValueError,
            KeyError,
            TypeError,
            OSError,
            ConfigError,
            RuntimeError,
            subprocess.SubprocessError,
        ) as exc:
            self.close_connection = True
            if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
                return
            try:
                self.reply({"error": str(exc)[:110] if isinstance(exc, ConfigError) else type(exc).__name__}, 400)
            except (BrokenPipeError, ConnectionResetError):
                pass

    do_PUT = do_DELETE = do_POST


def serve(args):
    host = Host(args)
    with ExitStack() as stack:
        stack.callback(host.close_simulator)
        for role, port in host.ports.items():
            server = ThreadingHTTPServer((host.server["bind_address"], port), Handler)
            server.host, server.role = host, role
            server.session_lock, server.session = threading.Lock(), None
            stack.callback(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
        print("Ready", host.base["mode"], host.ports, flush=True)
        try:
            while True:
                time.sleep(2)
                with host.lock:
                    # Leave a grace period for the edge to upload its timeout evidence.
                    if (host.run and not host.run.done.is_set()
                            and time.monotonic() - host.run.last_progress > IDLE_TIMEOUT_SECONDS + 60):
                        host.fail_lease("lease_expired")
        except KeyboardInterrupt:
            with host.lock:
                host.batch = None
                if host.run and not host.run.done.is_set():
                    host.run.failure = "server_shutdown"
                    host.finish({})
    return 0
