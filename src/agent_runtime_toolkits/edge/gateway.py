"""Loopback Chat Completions and tool boundary, shared by native agents."""
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
import time
from urllib.parse import urlsplit

from agent_runtime_toolkits.harnesses.model import MAX_RETRIES
from agent_runtime_toolkits.collectors.boundaries import context_size, byte_count


def encode(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def append(path, row):
    with path.open("ab") as out:
        out.write(encode(row) + b"\n")


def fixed(request, action, final):
    """A deterministic streaming model, never an executor."""
    names = [t["function"]["name"] for t in request.get("tools", [])]
    name = next((n for n in names if n.lower().endswith("workload")), None)
    if not name:
        raise ValueError(f"Workload tool not advertised: {names}")
    delta = dict(role="assistant")
    if final and "finish" not in names:
        delta.update(content="Done")
    else:
        args = {"message": "Done"} if final else {"action": action}
        function = dict(name="finish" if final else name, arguments=json.dumps(args))
        delta.update(tool_calls=[dict(index=0, id="call_" + secrets.token_hex(6),
                                      type="function", function=function)])
    reason = "tool_calls" if "tool_calls" in delta else "stop"
    for content, stop in ((delta, None), ({}, reason)):
        yield dict(id="chatcmpl-local", model=request["model"], created=int(time.time()),
                   object="chat.completion.chunk",
                   choices=[dict(index=0, delta=content, finish_reason=stop)])
    yield dict(id="chatcmpl-local", model=request["model"], created=int(time.time()),
               object="chat.completion.chunk", choices=[],
               usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110))


def upstream(model, key, request, timeout):
    url = urlsplit(model.base_url)
    connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    client = connection(url.hostname, url.port, timeout=timeout)
    try:
        client.request("POST", url.path.rstrip("/") + "/chat/completions",
                       body=encode({**request, "model": model.name, "stream_options": {"include_usage": True}}),
                       headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                                "Accept": "text/event-stream"})
        response = client.getresponse()
        if response.status in (408, 409, 425, 429) or response.status >= 500:
            raise ConnectionError(f"upstream HTTP {response.status}")
        if response.status != 200 or response.headers.get_content_type() != "text/event-stream":
            raise ValueError(f"Expected SSE, HTTP {response.status}")
        for line in response:
            if line.startswith(b"data:"):
                data = line[5:].strip()
                if data == b"[DONE]":
                    return
                if data:
                    yield json.loads(data)
        raise ConnectionError("Truncated SSE stream")
    finally:
        client.close()


class Gateway(ThreadingHTTPServer):
    def __init__(self, capture, worker, action, model=None, key=None, budget=None, deadline=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.prefix = "/" + secrets.token_hex(24)
        self.url = f"http://127.0.0.1:{self.server_port}" + self.prefix
        self.capture, self.worker, self.action = capture, worker, action
        self.path = capture.path
        self.pending = []
        self.model, self.key, self.budget, self.deadline = model, key, budget, deadline
        self.lock = threading.Lock()
        self.failure = None
        self.cost_known = True
        self.cost = self.turns = self.calls = self.feedback = 0
        self.markers = {}
        self.finished = False

    def check(self):
        if self.failure:
            raise RuntimeError(self.failure)
        if self.deadline and time.monotonic() >= self.deadline:
            raise TimeoutError("Task timeout")
        if self.budget and (not self.cost_known or self.cost >= self.budget):
            raise RuntimeError("Cost budget exhausted")

    def _charge(self, row):
        usage = row.get("usage", {})
        tokens = [usage.get(k) for k in ("prompt_tokens", "completion_tokens")]
        if not all(type(n) is int and n >= 0 for n in tokens):
            self.cost_known = False
            row["estimated_usd"] = None
            return False
        row["estimated_usd"] = (tokens[0] * self.model.input_per_million
                                + tokens[1] * self.model.output_per_million) / 1e6
        self.cost += row["estimated_usd"]
        return True

    def tool(self, body):
        self.check()
        start = time.monotonic_ns()
        action = body["action"]
        inv = secrets.token_hex(12)
        if action != self.action:
            raise ValueError("Unexpected workload action")
        # MCP bridges and Python executors omit the provider ID. Match in
        # dispatch order, consuming each streamed call exactly once.
        call_id = body.get("id") or (self.pending[0] if self.pending else None)
        if not call_id or call_id not in self.pending:
            raise ValueError("Unknown or already dispatched tool call")
        self.pending.remove(call_id)
        before, before_wait = self.capture.snapshot()
        self.worker.stdin.write(encode(action) + b"\n")
        self.worker.stdin.flush()
        result = json.loads(self.worker.stdout.readline())
        end = time.monotonic_ns()
        after, after_wait = self.capture.snapshot()
        marker = inv
        link = dict(turn=self.turns, request=self.request_id, tool_call_id=call_id,
                    invocation_id=inv, status="ok" if result["ok"] else "error")
        parent = self.capture.interval("tool_dispatch", start, time.monotonic_ns(), **link,
                                       before=before, after=after, before_wait_ns=before_wait, after_wait_ns=after_wait)
        self.capture.interval("tool_execute", result["start_ns"], result["end_ns"], **link,
                              source="workload", parent_event_id=parent, backend="workload_process",
                              tool=action, argument_bytes=len(encode(body)), combined_output_bytes=len(encode(result)))
        fmt = time.monotonic_ns()
        data = dict(receipt=marker, **result)
        row = dict(id=marker, turn=self.turns, native_id=body.get("id"), action=action,
                   argument_bytes=len(encode(body)), observation_bytes=len(encode(data)),
                   dispatch_ns=start, received_ns=end, **result)
        self.capture.interval("format_observations", fmt, time.monotonic_ns(), **link,
                              observations=[dict(tool_call_id=call_id, observation_bytes=row["observation_bytes"])])
        append(self.path / "tools.jsonl", row)
        if result["ok"]:
            self.calls += 1
            self.markers[marker] = call_id
        return data

    def stream(self, request):
        self.check()
        if request.get("stream") is not True:
            raise ValueError("Non-streaming request blocked")
        if self.pending:
            raise ValueError("Undispatched tool calls before next request")
        # Suppress ambient shell/filesystem tools from general purpose agents.
        allowed = {t["function"]["name"] for t in request.get("tools", [])
                   if t["function"]["name"].lower().endswith("workload") or t["function"]["name"] == "finish"}
        if "tools" in request:
            request["tools"] = [t for t in request["tools"] if t["function"]["name"] in allowed]
        self.finished = False
        self.turns += 1
        turn_start = time.monotonic_ns()
        messages = encode(request["messages"])
        observed = [key for key in self.markers if key.encode() in messages]
        sizes = context_size(request["messages"])
        inputs = sizes["_tool_inputs"]
        for marker in observed:
            key = self.markers[marker]
            if not any(t[0] == key for t in inputs):
                for message in request["messages"]:
                    if marker.encode() in encode(message):
                        inputs.append([key, byte_count(message.get("content"))])
                        break
        self.feedback += len(observed)
        for key in observed:
            del self.markers[key]
        if not self.model and self.turns > 1 and not observed:
            raise ValueError("Missing tool receipt in next model context")
        # Only restart a request while no semantic event has reached the agent.
        # Some services send a role-only prologue before an overload error.
        for attempt in range(MAX_RETRIES + 1):
            self.check()
            self.request_id = f"{self.turns}-{attempt + 1}"
            context_start = time.monotonic_ns()
            details = dict(turn=self.turns, request=self.request_id)
            definitions = encode(request.get("tools", []))
            start = time.monotonic_ns()
            self.capture.interval("context_measure", turn_start if attempt == 0 else context_start,
                                  start, **details, status="ok", **sizes, tool_definition_bytes=len(definitions))
            self.capture.interval("tool_expose", context_start, start, **details, status="ok",
                                  tool_count=len(allowed), tool_definition_bytes=len(definitions))
            calls = {}
            preamble = []
            retry = False
            self.pending = []
            row = dict(turn=self.turns, attempt=attempt + 1, start_ns=start, stream=True,
                       context_bytes=len(messages), messages=len(request["messages"]),
                       tools_bytes=len(encode(request.get("tools", []))), feedback=observed,
                       context_sha256=hashlib.sha256(messages).hexdigest(), chunks=0)
            try:
                timeout = self.deadline - time.monotonic() if self.deadline else None
                source = (upstream(self.model, self.key, request, timeout) if self.model
                          else fixed(request, self.action, bool(observed)))
                for event in source:
                    if event.get("error"):
                        raise ConnectionError("Upstream stream error")
                    if event.get("usage"):
                        row["usage"] = event["usage"]
                    for choice in event.get("choices", []):
                        delta = choice.get("delta", {})
                        for call in delta.get("tool_calls") or []:
                            # Some providers send the ID before the function name.
                            slot = calls.setdefault(call.get("index", 0), {"name": "", "id": None})
                            if call.get("id"):
                                slot["id"] = call["id"]
                            name = call.get("function", {}).get("name")
                            if name:
                                slot["name"] += name
                                if not any(tool.startswith(slot["name"]) for tool in allowed):
                                    raise ValueError("Unadvertised tool blocked")
                        if any(delta.get(k) for k in ("content", "tool_calls", "reasoning_content")):
                            row.setdefault("first_content_ns", time.monotonic_ns())
                            row["last_content_ns"] = time.monotonic_ns()
                        if choice.get("finish_reason"):
                            row["finish_reason"] = choice["finish_reason"]
                    if not row.get("first_content_ns"):
                        preamble.append(event)
                        continue
                    if preamble:
                        yield from preamble
                        preamble.clear()
                    row["response_id"] = event.get("id")
                    row["chunks"] += 1
                    yield event
                if not row.get("first_content_ns") or not row.get("finish_reason"):
                    raise ConnectionError("Incomplete model response")
                if any(c["name"] not in allowed or not c["id"] for c in calls.values()):
                    raise ValueError("Incomplete streamed tool call")
                self.pending = [c["id"] for c in calls.values() if c["name"] != "finish"]
                if len(set(self.pending)) != len(self.pending):
                    raise ValueError("Duplicate streamed tool ID")
                if self.model and not self._charge(row) and self.budget:
                    raise ValueError("Missing usage for cost protection")
                if self.budget and self.cost > self.budget:
                    raise RuntimeError("Cost budget exceeded")
                self.finished = self.feedback > 0 and not self.pending and row["finish_reason"] in ("stop", "tool_calls")
                row["ok"] = True
                return
            except (OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
                row["error"] = type(exc).__name__
                # Do not splice two streams once an SDK has consumed a delta.
                if row["chunks"] or attempt == MAX_RETRIES:
                    raise
                retry = True
            finally:
                end = time.monotonic_ns()
                status = "ok" if row.get("ok") else "error"
                usage = row.get("usage", {})
                # A truncated or failed stream can already have billable usage.
                if self.model and usage and "estimated_usd" not in row:
                    self._charge(row)
                self.capture.interval("model_request", start, end, **details, status=status,
                                      attempt=attempt + 1, streaming=True, response_id=row.get("response_id"),
                                      prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                                      total_tokens=usage.get("total_tokens"), usage_source="provider" if self.model else "fixture",
                                      first_content_ns=(row["first_content_ns"] - start if row.get("first_content_ns") else None),
                                      last_content_ns=(row["last_content_ns"] - start if row.get("last_content_ns") else None))
                if not retry:
                    self.capture.interval("model_turn", turn_start, end, **details, status=status)
                if status == "ok":
                    self.capture.interval("parse_actions", end, time.monotonic_ns(), **details,
                                          status=status, tool_call_ids=self.pending)
                append(self.path / "requests.jsonl", dict(**row, end_ns=end))
            delay = 2 ** attempt
            if self.deadline and self.deadline - time.monotonic() <= delay:
                raise TimeoutError("Insufficient task time for retry")
            time.sleep(delay)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data):
        raw = encode(data)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def mcp(self, body):
        g = self.server
        method, params = body["method"], body.get("params", {})
        if "id" not in body:
            self.send_response(202)
            self.end_headers()
            return
        reply = dict(jsonrpc="2.0", id=body["id"])
        if method == "initialize":
            reply["result"] = dict(protocolVersion="2025-06-18", capabilities={"tools": {}},
                                   serverInfo={"name": "edge", "version": "1"})
        elif method == "tools/list":
            reply["result"] = {"tools": [g.tool_spec]}
        elif method == "tools/call" and params["name"] == "workload":
            result = g.tool(params["arguments"])
            reply["result"] = dict(content=[dict(type="text", text=json.dumps(result))],
                                   isError=not result["ok"])
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = dict(code=-32601, message="Method not found")
        self.respond(reply)

    def do_GET(self):
        self.send_error(405)

    def do_POST(self):
        g = self.server
        if not self.path.startswith(g.prefix + "/"):
            self.send_error(404)
            return
        route = self.path[len(g.prefix):]
        sent = False
        with g.lock:
            try:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if route == "/mcp":
                    self.mcp(body)
                elif route == "/tool":
                    self.respond(g.tool(body))
                elif route == "/v1/chat/completions":
                    for chunk in g.stream(body):
                        if not sent:
                            self.send_response(200)
                            self.send_header("Content-Type", "text/event-stream")
                            self.end_headers()
                            sent = True
                        self.wfile.write(b"data: " + encode(chunk) + b"\n\n")
                    self.wfile.write(b"data: [DONE]\n\n")
                else:
                    raise ValueError("Unknown gateway route")
            except Exception as exc:
                g.failure = g.failure or f"{type(exc).__name__}: {exc}"
                if not sent:
                    self.send_error(400, "Bridge failed")
