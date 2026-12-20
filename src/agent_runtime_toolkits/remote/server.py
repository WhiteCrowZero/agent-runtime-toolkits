"""Serial host controller, separate HTTP listeners and short-lived per-role capabilities."""

import json
import re
import secrets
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
from .evidence import check_run, seal
from .plan import digest, node, plan, provider, request, settings
from .scenes import Worker, freeze


class Run:
    def __init__(self, host, case):
        self.host, self.case, self.plan = host, case, host.plan
        self.id = uuid4().hex
        self.h, self.w, self.n = self.plan["cases"][case]
        self.folder = host.path / case / self.id
        self.folder.mkdir(parents=True)
        self.model, self.tool, self.fixture = [secrets.token_hex(32) for _ in range(3)]
        self.mutex = threading.RLock()
        self.created = time.monotonic()
        self.server_node = node()
        self.done = threading.Event()
        self.connection = self.monitor = self.failure = None
        self.requests, self.tools, self.system, self.network = [], [], [], []
        self.session_url = host.local(self.w) + "/v1/sessions"
        self.scene = self.plan["scenes"][f"{self.w}/{self.n}"]

    def sample(self):
        period = self.plan["collection"]["server_interval_ms"] / 1000
        while not self.done.wait(period):
            self.system.append(system_sample())

    def open(self):
        if self.plan["collection"]["server_metrics"]:
            self.system.append(system_sample())
            self.monitor = threading.Thread(target=self.sample, daemon=True)
            self.monitor.start()
        lease = request(
            self.session_url,
            "POST",
            {"id": self.id, "index": self.n, "capability": self.tool},
            self.host.service_key,
        )
        self.action = lease["action"]
        desc = lease["spec"]["description"]
        direct = self.plan["model_trace"]["route"] == "direct_fixture"
        profile = self.host.cfg["models"][self.plan["profile"]]
        url = profile["fixture_url" if direct else "gateway_url"].removesuffix("/v1")
        cfg = {
            "model": self.plan["model"],
            "schema": SCHEMA,
            "description": desc,
            "prompt": f"Use the workload tool with action '{self.action}'. Report its result and finish.",
            "url": url + "/" + (self.fixture if direct else self.model),
            "tool_url": self.plan["routes"][self.w] + "/" + self.tool,
            "native_events": self.plan["collection"]["native_events"],
        }
        return {"case": self.case, "run_id": self.id, "harness": self.h, "cfg": cfg}

    def close(self):
        self.done.set()
        if self.monitor:
            self.monitor.join()
            self.system.append(system_sample())
        if self.connection:
            self.connection.close()
        url = self.session_url + "/" + self.id
        try:
            if not self.failure:
                result = request(url + "/result", key=self.host.service_key)
                self.tools = result["tools"]
                self.network.extend(result["network"])
        except (ConfigError, OSError):
            self.failure = "session_result"
        finally:
            try:
                request(url, "DELETE", key=self.host.service_key)
            except (ConfigError, OSError):
                self.failure = "session_cleanup"
        for row in self.requests:
            if "input" in row:
                row["feedback"] = [
                    t["receipt"] for t in self.tools if t["receipt"] in str(row["input"]["messages"])
                ]


class Session:
    def __init__(self, host, role, body):
        self.id = body["id"]
        self.tool = body["capability"]
        self.tools, self.network, self.seen = [], [], {}
        self.tmp = tempfile.TemporaryDirectory()
        index = body["index"]
        scene = host.base["scenes"][f"{role}/{index}"]
        try:
            self.worker = Worker(role, index, Path(self.tmp.name), scene, host.server.get("shader_cache"))
        except Exception:
            self.tmp.cleanup()
            raise
        self.action = self.worker.action
        desc = "Perform the workload action. Allowed action: " + self.action
        self.spec = {"name": "workload", "description": desc, "inputSchema": SCHEMA}

    def close(self):
        self.worker.close()
        self.tmp.cleanup()

    def call(self, body, stable_id):
        action = body["action"]
        if action != self.action:
            raise ValueError("Action not allowed")
        if stable_id is not None and stable_id in self.seen:
            return self.seen[stable_id]
        result = self.worker.call(action)
        receipt = uuid4().hex
        data = dict(receipt=receipt, **result)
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
        if stable_id is not None:
            self.seen[stable_id] = data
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
                "serverInfo": {"name": "edge", "version": "6"},
            }
        elif method == "tools/list":
            reply["result"] = {"tools": [self.spec]}
        elif method == "tools/call" and params["name"] == "workload":
            result = self.call(params["arguments"], ("mcp", body["id"]))
            reply["result"] = {
                "content": [{"type": "text", "text": json.dumps(result)}],
                "isError": not result["ok"],
            }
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
            native_required=True,
            model=model.name if model else "gpt-4o",
            price_source=model.price_source if model else None,
            scenes=freeze(Path(self.server["workload_root"]).resolve(), cfg["base"]["tasks"]),
        )
        self.key = cfg["control_key"]
        self.service_key = secrets.token_hex(32)
        self.ports = {
            **{k: self.server[k + "_port"] for k in ("control", "model", "fixture")},
            **{w: self.server["ports"][w] for w in self.base["workloads"]},
        }
        self.run = self.batch = None
        self.paused = self.any_success = False
        self.lock = threading.Lock()
        self.uploads = {}

    def local(self, role):
        bind = self.server["bind_address"]
        return f"http://{'127.0.0.1' if bind == '0.0.0.0' else bind}:{self.ports[role]}"

    def start(self, body):
        if body["base"] != self.cfg["base"]:
            raise ConfigError("Plan mismatch")
        frozen = plan(configure(self.base, body.get("control_group")), body)
        if body["preview"]:
            return frozen
        if self.batch or self.paused:
            raise ConfigError("Busy or paused")
        label = body["label"]
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}", label):
            raise ConfigError("Invalid output label")
        path = Path(self.server["output_root"]) / label
        rows = {}
        if body.get("resume"):
            if self.provider[0] or json.loads((path / "plan.json").read_bytes()) != frozen:
                raise ConfigError("Resume requires identical fixed plan")
            for line in (path / "batch.jsonl").read_bytes().splitlines():
                item = json.loads(line)
                result = check_run(path, frozen, item)
                if result["functional_pass"] and result["archive_ok"] and result["collection_complete"]:
                    rows[item["case"]] = item
            (path / f"batch-{uuid4().hex}.jsonl").write_bytes((path / "batch.jsonl").read_bytes())
        else:
            path.mkdir(mode=0o700, parents=True)
            (path / "plan.json").write_bytes(encode(frozen))
        self.path, self.plan, self.rows = path, frozen, rows
        self.batch = uuid4().hex
        self.publish()
        return {"batch_id": self.batch, "count": frozen["count"]}

    def publish(self):
        tmp = self.path / "batch.tmp"
        tmp.write_bytes(b"".join(encode(row) + b"\n" for row in self.rows.values()))
        tmp.replace(self.path / "batch.jsonl")

    def finish(self, evidence, checksum=None):
        run = self.run
        with run.mutex:
            run.close()
            result = seal(run, evidence)
            self.rows[run.case] = result
            self.publish()
            print(self.path.name, run.case, result["status"], flush=True)
            self.run = None
            if checksum:
                self.uploads[run.id] = (checksum, result)
            return result

    def control(self, handler, raw):
        path = handler.path
        if handler.command == "POST" and path == "/v1/batches":
            return self.start(json.loads(raw))
        if handler.command == "POST" and self.batch and path == f"/v1/batches/{self.batch}/next":
            if self.run:
                raise ConfigError("Already leased")
            for case in self.plan["cases"]:
                if case not in self.rows and not self.paused:
                    self.run = Run(self, case)
                    try:
                        return self.run.open()
                    except (OSError, ValueError, ConfigError, KeyError, TypeError, RuntimeError) as exc:
                        self.run.failure = "initialization:" + type(exc).__name__
                        return {"failed": self.finish({})}
            self.batch = None
            return {
                "complete": True,
                "paused": self.paused,
                "ok": not self.paused
                and all(r["functional_pass"] or r["status"] == "control" for r in self.rows.values()),
            }
        match = re.fullmatch(r"/v1/runs/([a-f0-9]{32})/evidence", path)
        if handler.command == "PUT" and match:
            uid = match[1]
            checksum = digest(raw)
            if checksum != handler.headers.get("X-Content-SHA256"):
                raise ValueError("Checksum mismatch")
            if uid in self.uploads and self.uploads[uid][0] == checksum:
                return self.uploads[uid][1]
            if self.run and uid == self.run.id:
                evidence = json.loads(raw)
                if evidence["run_id"] != uid:
                    raise ValueError("Wrong run")
                self.run.network.append(
                    {"role": "control", "start_ns": handler.started, "request_bytes": len(raw)}
                )
                return self.finish(evidence, checksum)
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
            if self.command == "POST" and self.path == "/v1/sessions" and not session:
                session = server.session = Session(host, role, json.loads(raw))
                return self.reply({"id": session.id, "action": session.action, "spec": session.spec})
            if self.command == "DELETE":
                if session and self.path == "/v1/sessions/" + session.id:
                    session.close()
                    server.session = None
                return self.reply({})
            if session and self.command == "GET" and self.path == "/v1/sessions/" + session.id + "/result":
                return self.reply({"tools": session.tools, "network": session.network})
            return self.reply({}, 404)
        if (
            self.command != "POST"
            or not session
            or self.path not in (f"/{session.tool}/mcp", f"/{session.tool}/v1/tools/call")
        ):
            return self.reply({}, 404)
        body = json.loads(raw)
        if self.path.endswith("/mcp"):
            value, status = session.mcp(body)
        else:
            value, status = session.call(body, body.get("id") or self.headers.get("Idempotency-Key")), 200
        count = self.reply(value, status)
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
                    "version": 6,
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
            if not 0 <= size <= 64 * 1024**2:
                self.close_connection = True
                return self.reply({}, 413)
            raw = self.rfile.read(size)
            if role in host.base["workloads"]:
                with self.server.session_lock:
                    return self.workload(raw)
            if role == "control":
                if not self.authorized(host.key):
                    return self.reply({}, 403)
                with host.lock:
                    return self.reply(host.control(self, raw))
            run = host.run
            if not run or run.done.is_set() or self.command != "POST":
                return self.reply({}, 404)
            body = json.loads(raw)
            if (
                role == "fixture"
                and not host.provider[0]
                and self.path == f"/{run.fixture}/v1/chat/completions"
            ):
                return stream.fixture(self, run, body)
            with run.mutex:
                if run.done.is_set():
                    return self.reply({}, 410)
                if role == "model" and self.path == f"/{run.model}/v1/chat/completions":
                    return stream.relay(self, run, raw, body)
            self.reply({}, 404)
        except (ValueError, KeyError, TypeError, OSError, ConfigError, RuntimeError) as exc:
            self.close_connection = True
            self.reply({"error": type(exc).__name__}, 400)

    do_PUT = do_DELETE = do_POST


def serve(args):
    host = Host(args)
    with ExitStack() as stack:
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
                    if host.run and time.monotonic() - host.run.created > host.server.get(
                        "lease_seconds", 1800
                    ):
                        host.run.failure = "lease_expired"
                        host.finish({})
                        host.batch = None
        except KeyboardInterrupt:
            if host.run:
                host.run.failure = "server_shutdown"
                host.finish({})
    return 0
