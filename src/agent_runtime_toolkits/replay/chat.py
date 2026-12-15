"""Strict, sequential OpenAI-compatible Chat Completions tapes for external SDKs."""

import json
import secrets
import time
from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.request import HTTPRedirectHandler, Request, build_opener

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def initial_state(task, workspace: Path):
    files = []
    if not task.container_cwd:
        for path in sorted(workspace.rglob("*")):
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise ConfigError("Record/replay requires a workspace of regular files and directories")
            files.append(
                (
                    str(path.relative_to(workspace)),
                    path.stat().st_mode,
                    sha256(path.read_bytes()).hexdigest() if path.is_file() else None,
                )
            )
    return digest([task.inputs, task.instruction, task.container_cwd, files])


def check_response(frames, streaming):
    previous = 0
    for frame in frames:
        delay = frame.get("delay_ns", 0)
        if type(delay) is not int or delay < previous:
            raise ValueError("Invalid frame timing")
        previous = delay
    if not frames:
        raise ValueError("Empty model response")
    if not streaming:
        message = json.loads("".join(frame["body"] for frame in frames))
        if not isinstance(message, dict) or not message.get("choices") or message.get("error"):
            raise ValueError("Invalid completion")
        return
    data = [
        line[5:].strip() for frame in frames for line in frame["body"].splitlines() if line.startswith("data:")
    ]
    if not data or data[-1] != "[DONE]":
        raise ValueError("Missing SSE end marker")
    complete = False
    for line in data[:-1]:
        obj = json.loads(line)
        if obj.get("error"):
            raise ValueError("SSE error")
        complete |= any(c.get("finish_reason") is not None for c in obj.get("choices", ()))
    if not complete:
        raise ValueError("Missing final choice")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        session = self.server.session
        try:
            self.connection.settimeout(15)
            if (
                self.path != "/v1/chat/completions"
                or self.headers.get("Authorization") != "Bearer " + session.token
            ):
                self.send_error(403)
                return
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 64 * 1024**2:
                raise ValueError("Invalid payload size")
            body = self.rfile.read(length)
            request = json.loads(body)
            streaming = bool(request.get("stream"))
            key = digest(request)
            session.requests += 1
            if session.failed:
                raise ValueError("Previous request failed")
            if session.mode == "record":
                session.forward(self, key, body, streaming)
            else:
                frames = session.match(key)
                self.headers_for(streaming)
                start = time.monotonic_ns()
                for frame in frames:
                    if session.timing == "recorded":
                        remaining = frame["delay_ns"] - (time.monotonic_ns() - start)
                        if remaining > 0:
                            if session.stop.wait(remaining / 1e9):
                                raise TimeoutError("Stopped during timed replay")
                    self.wfile.write(frame["body"].encode())
                    self.wfile.flush()
                session.hits += 1
        except Exception as exc:
            session.failed = session.failed or type(exc).__name__
            if not getattr(self, "sent", False):
                self.send_error(400, "Recording or replay failed")

    def headers_for(self, stream):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        self.sent = True


class ChatSession:
    """The replay branch has no forwarding fallback, even on exhaustion or invalid input."""

    def __init__(self, mode="online", reference=None, timing="immediate"):
        if mode not in ("online", "record", "replay") or (mode == "replay") != bool(reference):
            raise ConfigError("Invalid model mode or recording reference")
        if timing not in ("immediate", "recorded") or (mode != "replay" and timing != "immediate"):
            raise ConfigError("Recorded timing requires replay")
        self.mode, self.reference, self.timing = mode, reference, timing
        self.stop = Event()
        self.cpu_ns = None
        self.requests = self.hits = self.upstream = 0
        self.entries = []
        self.failed = self.server = self.thread = self.identity = None
        self.token = secrets.token_hex(24) if mode != "online" else None

    @property
    def metadata(self):
        return dict(
            mode=self.mode,
            source=self.reference,
            timing=self.timing if self.mode == "replay" else None,
            matching="canonical_json_sha256_v1" if self.mode != "online" else None,
        )

    def bind(self, model):
        if self.mode == "online":
            return model
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.server.session = self
        return replace(model, base_url=f"http://127.0.0.1:{self.server.server_port}/v1")

    def start(self, archive, model, secret, task, workspace, source, image):
        if self.mode == "online":
            return
        self.identity = dict(
            harness=task.config.harness_id,
            version=source.version,
            protocol=model.protocol,
            model=model.name,
            image_id=image.id,
            initial_sha256=initial_state(task, workspace),
        )
        if self.mode == "replay":
            try:
                recording = RunArchive.open(archive.path.parents[1], self.reference)
                recording.verify()
                tape = recording._read_json("replay/chat.json")
            except (OSError, ValueError) as exc:
                self.failed = "invalid_recording_archive"
                raise ConfigError("Missing or corrupt model recording") from exc
            if (
                tape.get("schema_version") != 1
                or not tape.get("complete")
                or not tape.get("entries")
                or tape.get("identity") != self.identity
                or "replay/chat.json" not in recording.inspect()["manifest"].get("evidence_sha256", {})
            ):
                self.failed = "recording_identity_or_completeness"
                raise ConfigError("Recording input, image, model or Harness mismatch")
            if not isinstance(tape["entries"], list):
                raise ConfigError("Invalid recording sequence")
            self.entries = tape["entries"]
            for entry in self.entries:
                check_response(entry["frames"], entry["streaming"])
        else:
            self.endpoint, self.secret = model.base_url + "/chat/completions", secret
        def serve():
            start = time.thread_time_ns()
            try:
                self.server.serve_forever(0.05)
            finally:
                self.cpu_ns = time.thread_time_ns() - start

        self.thread = Thread(target=serve, daemon=True)
        self.thread.start()

    def match(self, key):
        if self.hits >= len(self.entries) or key != self.entries[self.hits]["request_sha256"]:
            self.failed = "unexpected_request"
            raise ValueError("Request sequence mismatch")
        return self.entries[self.hits]["frames"]

    def forward(self, handler, key, body, streaming):
        self.upstream += 1
        request = Request(
            self.endpoint,
            data=body,
            headers={"Authorization": "Bearer " + self.secret, "Content-Type": "application/json"},
        )
        start = time.monotonic_ns()
        frames = []
        with build_opener(_NoRedirect).open(request, timeout=60) as response:
            handler.headers_for(streaming)
            for chunk in response if streaming else [response.read()]:
                text = chunk.decode()
                if self.secret in text or self.token in text:
                    raise ValueError("Credential echoed in response")
                frames.append(dict(delay_ns=time.monotonic_ns() - start, body=text))
                handler.wfile.write(chunk)
                handler.wfile.flush()
        check_response(frames, streaming)
        self.entries.append(dict(request_sha256=key, streaming=streaming, frames=frames))

    def finish(self, archive, completed):
        if self.mode == "online":
            return "not_applicable"
        if self.server:
            self.stop.set()
            if self.thread and self.thread.is_alive():
                self.server.shutdown()
                self.thread.join()
            self.server.server_close()
        if not self.entries or (self.mode == "replay" and self.hits != len(self.entries)):
            self.failed = self.failed or "unconsumed_or_empty"
        if self.mode == "record":
            if not completed:
                self.failed = self.failed or "incomplete_execution"
            archive.write_json(
                "replay/chat.json",
                dict(schema_version=1, complete=not self.failed, identity=self.identity, entries=self.entries),
            )
        if self.mode == "record":
            status = "error" if self.failed else "recorded"
        else:
            status = "mismatch" if self.failed else "matched"
        archive.write_json(
            "replay/receipt.json",
            dict(
                **self.metadata,
                status=status,
                error=self.failed,
                requests=self.requests,
                hits=self.hits,
                expected=len(self.entries),
                upstream_requests=self.upstream, proxy_thread_cpu_ns=self.cpu_ns,
            ),
        )
        return status
