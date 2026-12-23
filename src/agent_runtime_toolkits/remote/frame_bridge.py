"""Task-local edge transport. Keep PNGs out of the six SDK conversation histories."""

import ctypes
import http.client
import json
import os
import secrets
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def attach(messages, image):
    # A user message after the complete group of tool results preserves tool pairing.
    part = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image["data"]}}
    if messages[-1]["role"] == "user":
        content = messages[-1]["content"]
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        messages[-1]["content"] = [*content, part]
    else:
        messages.append({"role": "user", "content": [part]})


class ClientDisconnected(Exception):
    """The local SDK closed its socket while we were replying."""


class FrameHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle_one_request(self):
        self.command = None
        try:
            super().handle_one_request()
        except ClientDisconnected:
            self.close_connection = True
        except (BrokenPipeError, ConnectionResetError):
            if self.command is not None:
                raise  # Do not swallow resets from an upstream model or MCP server.
            self.close_connection = True

    def parse_request(self):
        try:
            return super().parse_request()
        except ConnectionResetError:
            self.close_connection = True
            return False

    def send_error(self, *args, **kwargs):
        try:
            super().send_error(*args, **kwargs)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def write_client(self, data):
        # Only catch failures on the local socket, never response.read/read1.
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ClientDisconnected from exc

    def flush_headers(self):
        try:
            super().flush_headers()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ClientDisconnected from exc

    def do_POST(self):
        # Pin this HTTP request to the lease that accepted it, including late replies.
        route = self.server.route
        if route is None:
            return self.send_error(410)
        model = self.path == self.server.prefix + "/v1/chat/completions"
        if not model and self.path != self.server.prefix + "/mcp":
            return self.send_error(404)
        size = int(self.headers.get("Content-Length", "-1"))
        if not 0 <= size <= 64 * 1024**2:
            return self.send_error(413)
        try:
            raw = self.rfile.read(size)
        except ConnectionResetError:
            self.close_connection = True
            return
        if len(raw) != size:
            self.close_connection = True
            return
        url = route.model if model else route.tool
        cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        conn = cls(url.hostname, url.port, timeout=self.server.timeout_s)
        try:
            if model and route.frame is not None:
                body = json.loads(raw)
                # The OpenHands tool-free condenser is a text-only auxiliary request.
                if body.get("stream") or body.get("tools"):
                    with self.server.lock:
                        attach(body["messages"], route.frame)
                    raw = encode(body)
            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
            conn.request("POST", url.path, raw, headers)
            response = conn.getresponse()
            if model:
                self.stream(response)
            else:
                self.mcp(response, route)
        finally:
            conn.close()

    def mcp(self, response, route):
        raw = response.read()
        if response.status == 202:
            # MCP notifications have no result for the SDK to consume.
            raw = b""
        if response.status == 200:
            reply = json.loads(raw)
            result = reply.get("result", {})
            if "content" in result:
                content = []
                for part in result["content"]:
                    if part.get("type") != "image":
                        content.append(part)
                        continue
                    # A retried old MCP invocation must not replace a newer view.
                    step = result.pop("_meta")["frame_step"]
                    with self.server.lock:
                        if step > route.step:
                            route.frame, route.step = part, step
                result["content"] = content
                raw = encode(reply)
        self.send_response(response.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if raw:
            self.write_client(raw)

    def stream(self, response):
        self.send_response(response.status)
        for key in ("Content-Type", "Retry-After", "Cache-Control", "X-Request-Id"):
            if key in response.headers:
                self.send_header(key, response.headers[key])
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        while block := response.read1(16384):
            self.write_client(b"%x\r\n" % len(block) + block + b"\r\n")
        self.write_client(b"0\r\n\r\n")

    def do_GET(self):
        self.send_error(405)

    do_DELETE = do_GET


def main():
    # The launcher execs the meter and then the collector with the same PID.
    if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() != int(sys.argv[1]):
        raise SystemExit(1)
    cfg = json.load(sys.stdin)
    if cfg.get("observer"):
        (Path(cfg["observer"]) / "cgroup.procs").write_text("0")
    with ThreadingHTTPServer(("127.0.0.1", 0), FrameHandler) as server:
        server.route = server
        server.model = urlsplit(cfg["url"] + "/v1/chat/completions")
        server.tool = urlsplit(cfg["tool_url"] + "/mcp")
        server.frame, server.step = cfg.pop("image"), 0
        server.lock = threading.Lock()
        server.prefix = "/" + secrets.token_hex(32)
        server.timeout_s = cfg["timeout"]
        print(f"http://127.0.0.1:{server.server_port}{server.prefix}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
