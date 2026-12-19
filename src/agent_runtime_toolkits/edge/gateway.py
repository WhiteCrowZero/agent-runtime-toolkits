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
    def __init__(self, path, worker, action, model=None, key=None, budget=None, deadline=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.prefix = "/" + secrets.token_hex(24)
        self.url = f"http://127.0.0.1:{self.server_port}" + self.prefix
        self.path, self.worker, self.action = path, worker, action
        self.model, self.key, self.budget, self.deadline = model, key, budget, deadline
        self.lock = threading.Lock()
        self.failure = None
        self.cost = self.turns = self.calls = self.feedback = 0
        self.markers = {}
        self.finished = False

    def check(self):
        if self.failure:
            raise RuntimeError(self.failure)
        if self.deadline and time.monotonic() >= self.deadline:
            raise TimeoutError("Task timeout")
        if self.budget and self.cost >= self.budget:
            raise RuntimeError("Cost budget exhausted")

    def tool(self, body):
        self.check()
        start = time.monotonic_ns()
        action = body["action"]
        self.worker.stdin.write(encode(action) + b"\n")
        self.worker.stdin.flush()
        result = json.loads(self.worker.stdout.readline())
        end = time.monotonic_ns()
        marker = secrets.token_hex(12)
        data = dict(receipt=marker, **result)
        row = dict(id=marker, turn=self.turns, native_id=body.get("id"), action=action,
                   argument_bytes=len(encode(body)), observation_bytes=len(encode(data)),
                   dispatch_ns=start, received_ns=end, **result)
        append(self.path / "tools.jsonl", row)
        if result["ok"]:
            self.calls += 1
            self.markers[marker] = self.calls
        return data

    def stream(self, request):
        self.check()
        if request.get("stream") is not True:
            raise ValueError("Non-streaming request blocked")
        # Suppress ambient shell/filesystem tools from general purpose agents.
        allowed = {t["function"]["name"] for t in request.get("tools", [])
                   if t["function"]["name"].lower().endswith("workload") or t["function"]["name"] == "finish"}
        if "tools" in request:
            request["tools"] = [t for t in request["tools"] if t["function"]["name"] in allowed]
        self.turns += 1
        messages = encode(request["messages"])
        observed = [key for key in self.markers if key.encode() in messages]
        self.feedback += len(observed)
        for key in observed:
            del self.markers[key]
        if not self.model and self.turns > 1 and not observed:
            raise ValueError("Missing tool receipt in next model context")
        for attempt in range(MAX_RETRIES + 1):
            self.check()
            start = time.monotonic_ns()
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
                            tool = call.get("function", {}).get("name")
                            if tool and tool not in allowed:
                                raise ValueError("Unadvertised tool blocked")
                        if any(delta.get(k) for k in ("content", "tool_calls", "reasoning_content")):
                            row.setdefault("first_content_ns", time.monotonic_ns())
                        if choice.get("finish_reason"):
                            row["finish_reason"] = choice["finish_reason"]
                    row["chunks"] += 1
                    yield event
                if not row.get("first_content_ns") or not row.get("finish_reason"):
                    raise ConnectionError("Incomplete model response")
                if self.model:
                    usage = row.get("usage", {})
                    if "prompt_tokens" in usage and "completion_tokens" in usage:
                        self.cost += (usage["prompt_tokens"] * self.model.input_per_million
                                      + usage["completion_tokens"] * self.model.output_per_million) / 1e6
                    elif self.budget:
                        raise ValueError("Missing usage for cost protection")
                self.finished = self.feedback > 0 and row["finish_reason"] in ("stop", "tool_calls")
                row["ok"] = True
                return
            except (OSError, http.client.HTTPException) as exc:
                row["error"] = type(exc).__name__
                # Do not splice two streams once an SDK has consumed a delta.
                if row["chunks"] or attempt == MAX_RETRIES:
                    raise
            finally:
                append(self.path / "requests.jsonl", dict(**row, end_ns=time.monotonic_ns()))
            time.sleep(2 ** attempt)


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
