"""Chat Completions gateway with streaming observation."""

import http.client
import json
import queue
import re
import threading
from time import monotonic_ns as now, sleep
from urllib.parse import urlsplit
from uuid import uuid4

from ..config import ConfigError
from ..edge.gateway import encode, fixed
from ..edge.model import MAX_RETRIES
from .comparison import check_decision, normalize, verify_frame

OBSERVER_GRACE = 2
MODEL_KEEPALIVE_IDLE_NS = 60_000_000_000


class Events:
    def __init__(self, row):
        self.row = row
        self.buffer = b""
        self.data = []
        self.calls = {}
        self.text = []

    def feed(self, block, received, written):
        lines = (self.buffer + block).split(b"\n")
        self.buffer = lines.pop()
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                self.data.append(line[5:].lstrip())
            elif not line and self.data:
                payload = b"\n".join(self.data)
                self.data.clear()
                if payload == b"[DONE]":
                    self.row["done"] = True
                else:
                    self.event(json.loads(payload), received, written)

    def event(self, event, received, written):
        row = self.row
        row["events"] += 1
        if event.get("usage"):
            row["usage"] = event["usage"]
        if event.get("error"):
            row["error"] = "provider_event"
        for choice in event.get("choices", []):
            delta = choice.get("delta", {})
            if choice.get("finish_reason"):
                row["finish_reason"] = choice["finish_reason"]
            if delta.get("reasoning_content"):
                row.setdefault("first_reasoning_ns", received)
            if delta.get("content"):
                if not isinstance(delta["content"], str):
                    raise ValueError("Unexpected stream content")
                self.text.append(delta["content"])
                self.mark("text", received, written)
            for item in delta.get("tool_calls", []):
                call = self.calls.setdefault(
                    (choice.get("index", 0), item.get("index", 0)), {"id": "", "name": "", "arguments": ""}
                )
                fn = item.get("function", {})
                call["id"] += item.get("id") or ""
                call["name"] += fn.get("name") or ""
                call["arguments"] += fn.get("arguments") or ""
                if fn.get("name") or fn.get("arguments"):
                    self.mark("tool", received, written)

    def mark(self, kind, received, written):
        self.row.setdefault("first_" + kind + "_ns", received)
        self.row.setdefault("first_content_ns", received)
        self.row.setdefault("first_content_written_ns", written)
        self.row["last_content_ns"] = received

    def consume(self, blocks):
        while (entry := blocks.get()) is not None:
            try:
                self.feed(*entry)
            except (ValueError, KeyError, AttributeError, TypeError, RecursionError, OverflowError):
                self.row["error"] = "sse_parse"
        self.row.update(text="".join(self.text), calls=list(self.calls.values()))


def auxiliary(run, body):
    # The native OpenHands condenser sends a tool-free JSON completion.
    return run.h == "openhands" and not body.get("tools") and body.get("stream", False) is False


def fixture(handler, run, body):
    if auxiliary(run, body):
        return handler.reply({
            "id": "chatcmpl-local", "object": "chat.completion", "model": body["model"],
            "created": 0, "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": "Summary"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
        })
    final = any("receipt" in str(m) and re.search(r"[a-f0-9]{32}", str(m)) for m in body["messages"])
    if final and run.w == "tau2-bench" and not run.plan.get("calibration"):
        chunks = fixed(body, '{"name":"done"}', False)
    else:
        chunks = fixed(body, run.action, final)
    raw = b"".join(b"data: " + encode(c) + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"
    handler.reply(raw, kind="text/event-stream")


def has_image(messages, receipt=None, *, archived=False):
    """Check the actual wire content, including images relocated after a tool message."""
    found = receipt is None
    for msg in messages:
        content = msg.get("content")
        if not found:
            found = receipt in str(content)
        if found and isinstance(content, list):
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "image_url":
                    continue
                image = part.get("image_url")
                if archived and isinstance(image, dict) and image.get("image_ref"):
                    return True
                if isinstance(image, dict) and re.match(r"data:image/[^;]+;base64,.+", image.get("url") or ""):
                    return True
    return False


def local_stop(handler, run, body):
    """Complete the SDK protocol locally. Never submit or meter a synthetic model turn."""
    if auxiliary(run, body):
        return fixture(handler, run, body)
    # Some SDKs omit tools on their final request.
    if not any(t.get("function", {}).get("name", "").endswith("workload") for t in body.get("tools", [])):
        body = dict(body, tools=[{"function": {"name": "workload"}}])
    chunks = list(fixed(body, "", True))
    chunks[-1]["usage"] = dict(prompt_tokens=0, completion_tokens=0, total_tokens=0)
    raw = b"".join(b"data: " + encode(c) + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"
    return handler.reply(raw, kind="text/event-stream")


def restore_description(run, body):
    # Only restore this session's own workload spec, retaining the native provenance wrapper.
    if run.h != "zeroclaw" or not getattr(run, "description", None):
        return False
    for tool in body.get("tools", []):
        fn = tool.get("function", {})
        if fn.get("name") == "edge__workload":
            desc = fn.get("description", "")
            if run.description in desc:
                return False
            wrapper = re.fullmatch(r"(<mcp-tool-description [^>]+>).*?(</mcp-tool-description>)", desc, re.S)
            fn["description"] = (wrapper[1] + run.description + wrapper[2]) if wrapper else run.description
            return True
    return False


def redact_tool_routes(messages, tokens):
    """Mask this lease's routes only in textual tool feedback, never in instructions or calls."""
    def mask(text):
        for token in tokens:
            text = text.replace(token, "[redacted]")
        return text

    for message in messages:
        if message.get("role") != "tool":
            continue
        content = message.get("content")
        if isinstance(content, str):
            message["content"] = mask(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    part["text"] = mask(part["text"])


def relay(handler, run, raw, body):
    if getattr(run, "termination_reason", None):
        return local_stop(handler, run, body)
    received_bytes = len(raw)
    changed = restore_description(run, body)
    if "comparison" in run.plan:
        normalize(body, run.plan)
        changed = True
    if changed:
        raw = encode(body)
    model, _ = run.host.provider
    plain = auxiliary(run, body)
    if (not plain and body.get("stream") is not True) or body.get("model") != run.plan["model"]:
        raise ValueError("Unexpected model or stream mode")
    if run.h == "dsh":
        settings = run.plan["dsh"]
        if body.get("reasoning_effort") != settings["reasoning_effort"]:
            raise ConfigError("DSH reasoning effort mismatch")
        if settings["thinking_format"] in ("deepseek", "zai"):
            thinking = body.get("thinking")
            if not isinstance(thinking, dict) or thinking.get("type") != "enabled":
                raise ConfigError("DSH thinking must be enabled")
    if getattr(run, "current_frame", None) and not plain:
        if not verify_frame(body, run.current_frame, run.frame_receipt):
            run.failure = run.termination_reason = "visual_mismatch"
            return local_stop(handler, run, body)
    elif not plain and getattr(run, "initial_image", None) and not run.requests:
        if not has_image(body["messages"]):
            raise ValueError("Initial visual observation was not transmitted")
    # Native tools may read their own provider/MCP profiles. Only per-run routes
    # in tool text are recoverable. Never forward a remaining capability.
    if not changed and b"\\u" in raw:
        raw = encode(body)
    routes = (run.model, run.tool)
    masked = any(token.encode() in raw for token in routes)
    if masked:
        redact_tool_routes(body["messages"], routes)
        raw = encode(body)
    if any(token.encode() in raw for token in (*routes, run.fixture, run.host.key)):
        raise ValueError("Capability leaked into model context")
    if run.host.paused or getattr(run, "retry_exhausted", False):
        return handler.reply({"error": "upstream paused or exhausted"}, 400)
    previous = run.requests[-1] if run.requests else {}
    retry = getattr(run, "failed_payload", None) == raw
    turn = previous["turn_id"] if retry else previous.get("turn_id", 0) + 1
    first = previous["attempt"] + 1 if retry else 1
    limit = 1 + MAX_RETRIES
    if first > limit:
        return handler.reply({"error": "attempt limit"}, 400)
    if "comparison" in run.plan and not plain and not retry:
        if reason := check_decision(run):
            run.failure = run.termination_reason = reason
            return local_stop(handler, run, body)
    # Long local tool waits can outlive the provider's idle connection.
    # Close only between responses, before sending any bytes of the next turn.
    if (model and run.connection and previous.get("end_ns") is not None
            and handler.started - previous["end_ns"] >= MODEL_KEEPALIVE_IDLE_NS):
        run.connection.close()
    for attempt in range(first, limit + 1):
        if attempt > first:
            sleep(0.5 * 2 ** (attempt - 2))
        if not _attempt(handler, run, raw, body, plain, turn, attempt, bool(model) and attempt < limit,
                        received_bytes if attempt == first else 0, masked):
            return
        if getattr(run, "done", None) and run.done.is_set():
            return


def _attempt(handler, run, raw, body, plain, turn, attempt, can_retry, received_bytes, masked=False):
    """Retry only before committing a response to the downstream client."""
    model, secret = run.host.provider
    row = {
        "role": "auxiliary" if plain else "agent",
        "request_id": uuid4().hex,
        "session_id": run.id,
        "turn_id": turn,
        "attempt": attempt,
        "start_ns": handler.started if attempt == 1 else now(),
        "request_bytes": len(raw),
        "received_bytes": received_bytes,
        "response_bytes": 0,
        "events": 0,
        "blocks": 0,
        "dropped_bytes": 0,
        "feedback": [t["receipt"] for t in run.tools if t["receipt"] in str(body["messages"])],
        "schema_bytes": len(encode(body.get("tools", []))),
        "messages": len(body["messages"]),
    }
    if masked:
        row["tool_route_redacted"] = True
    if "comparison" in run.plan and not plain:
        row["decision"] = run.decisions
    if getattr(run, "current_frame", None) and not plain:
        row["frame_receipt"] = run.frame_receipt
    run.failed_payload = None
    run.last_progress = now() / 1e9
    run.requests.append(row)
    capture = run.plan["model_trace"]["gateway_capture"]
    if capture:
        row["input"] = body
    url = urlsplit(model.base_url if model else run.host.local("fixture") + "/" + run.fixture + "/v1")
    expected = "application/json" if plain else "text/event-stream"
    headers = {"Content-Type": "application/json", "Accept": expected}
    if model:
        headers["Authorization"] = "Bearer " + secret
    blocks = queue.Queue(128)
    payload = bytearray()
    # A late decoder must never mutate a request after it has been archived.
    decoded = {"events": 0}
    observer = (threading.Thread(target=Events(decoded).consume, args=(blocks,), daemon=True)
                if capture and not plain else None)
    if observer:
        observer.start()
    if not run.connection:
        cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        run.connection = cls(url.hostname, url.port, timeout=120)
    committed = False
    conn = run.connection
    try:
        row.update(upstream_ns=now(), reused=conn.sock is not None, proxy=False)
        conn.request("POST", url.path.rstrip("/") + "/chat/completions", raw, headers)
        run.upstream = conn.sock
        if getattr(run, "done", None) and run.done.is_set():
            raise ConnectionAbortedError("Run closed")
        response = conn.getresponse()
        row.update(headers_ns=now(), status=response.status, content_type=response.headers.get_content_type())
        if model and response.status in (401, 403, 404):
            run.host.paused = True
        if model and (response.status in (408, 409, 425, 429) or 500 <= response.status < 600):
            if can_retry:
                row["error"] = "retryable_http"
                row["delivered_bytes"] = 0
                response.close()
                conn.close()
                return True
            run.retry_exhausted = True
        # Even a 200 can disconnect before the first SSE block.
        block = response.read1(16384)
        if response.status == 200 and not block:
            raise http.client.RemoteDisconnected("Empty upstream body")
        committed = True
        handler.send_response(response.status)
        for key in ("Content-Type", "Retry-After", "Cache-Control", "X-Request-Id"):
            if key in response.headers:
                handler.send_header(key, response.headers[key])
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        while block:
            received = now()
            if block.strip() and not block.lstrip().startswith(b":"):
                run.last_progress = received / 1e9
            handler.wfile.write(b"%x\r\n" % len(block) + block + b"\r\n")
            written = now()
            row.setdefault("first_block_ns", received)
            row.update(
                last_written_ns=written,
                blocks=row["blocks"] + 1,
                response_bytes=row["response_bytes"] + len(block),
            )
            if plain and capture and response.status == 200:
                payload.extend(block)
            elif capture and response.status == 200:
                try:
                    blocks.put_nowait((block, received, written))
                except queue.Full:
                    row["dropped_bytes"] += len(block)
                    row.setdefault("first_lost_block", row["blocks"])
                    row["last_lost_block"] = row["blocks"]
            elif response.status >= 400:
                row["diagnostic"] = (row.get("diagnostic", "") + block.decode(errors="replace"))[:512]
            block = response.read1(16384)
        handler.wfile.write(b"0\r\n\r\n")
    except (OSError, http.client.HTTPException) as exc:
        conn.close()
        row["error"] = type(exc).__name__
        if not committed:
            if can_retry:
                return True
            if model:
                run.retry_exhausted = True
            row["delivered_bytes"] = handler.reply({"error": "upstream unavailable"}, 502)
        handler.close_connection = True
    finally:
        run.upstream = None
        row["end_ns"] = now()
        if observer:
            try:
                blocks.put(None, timeout=OBSERVER_GRACE)
            except queue.Full:
                # The producer is finished. Reserve one slot so even a late
                # consumer will exit instead of waiting for another block.
                try:
                    blocks.get_nowait()
                except queue.Empty:
                    pass
                blocks.put_nowait(None)
                row["error"] = "observer_failed"
            else:
                observer.join(timeout=OBSERVER_GRACE)
            if observer.is_alive() or "calls" not in decoded:
                row["error"] = "observer_failed"
            elif row.get("error") != "observer_failed":
                row.update(decoded)
        if plain and capture and row.get("status") == 200:
            try:
                data = json.loads(payload)
                choice = data["choices"][0]
                row.update(text=choice["message"]["content"], finish_reason=choice["finish_reason"],
                           usage=data.get("usage"))
            except (ValueError, KeyError, IndexError, TypeError):
                row["error"] = "json_parse"
        row["ok"] = bool(
            row.get("status") == 200
            and not row.get("error")
            and not row["dropped_bytes"]
            and row.get("content_type") == expected
            and (
                not capture or (row.get("finish_reason") and (
                    row.get("text") if plain else row.get("done") and row.get("first_content_ns")
                ))
            )
        )
        if not row["ok"]:
            run.failed_payload = raw
        if model and row.get("status") == 400 and not run.host.any_success:
            # Even the first episode can contain a bad tool turn or an oversized
            # context. Keep the configuration guard for unexplained rejections.
            diagnostic = row.get("diagnostic", "").lower()
            if not any(reason in diagnostic for reason in (
                "context_length_exceeded", "maximum context length", "context window exceeded",
                "tool_call_id", "invalid tool call", "reasoning_content", "invalid image data",
            )):
                run.host.paused = True
        run.host.any_success |= row["ok"]
        usage = row.get("usage") or {}
        if "comparison" in run.plan and model and row["ok"]:
            cfg = run.plan["comparison"]
            # Exact provider token counts are available only after the response.
            if (usage.get("prompt_tokens", 0) or 0) > cfg["context_window"] - cfg["max_output_tokens"]:
                run.failure = run.termination_reason = "context_budget_exceeded"
            elif (usage.get("completion_tokens", 0) or 0) > cfg["max_output_tokens"]:
                run.failure = run.termination_reason = "output_budget_exceeded"
        row["usage_source"] = ("provider" if model else "fixture") if usage else "missing"
        row["estimated_usd"] = None
        if model and all(type(usage.get(k)) is int for k in ("prompt_tokens", "completion_tokens")):
            row["estimated_usd"] = (
                usage["prompt_tokens"] * model.input_per_million
                + usage["completion_tokens"] * model.output_per_million
            ) / 1e6
