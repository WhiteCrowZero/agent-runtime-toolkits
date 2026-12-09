"""Deterministic model fixture for the project's single Harbor smoke task."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Lock, Thread
from typing import Any
from uuid import uuid4

from agent_runtime_toolkits.adapters.harbor import import_harbor
from agent_runtime_toolkits.adapters.terminus import run_terminus_trial


_MODEL = "fixture-terminus"
_COMMAND = "printf 'OK\\n' > /workspace/result.txt\n"
_RESPONSES = (
    {"analysis": "The file is missing.", "plan": "Write it.", "commands": [
        {"keystrokes": _COMMAND, "duration": 0.2},
    ], "task_complete": False},
    {"analysis": "The write completed.", "plan": "Finish.", "commands": [], "task_complete": True},
)


class WriteOkFixture:
    """Consume the small expected dialogue in order and reject any divergence."""

    def __init__(self) -> None:
        self.matched = 0
        self.rejected = 0
        self._lock = Lock()

    def answer(self, document: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            messages = document.get("messages")
            if (
                self.matched >= len(_RESPONSES)
                or document.get("model") != _MODEL
                or document.get("stream") is True
                or not isinstance(messages, list)
                or not all(isinstance(row, dict) for row in messages)
            ):
                return self._reject()
            user_text = [row.get("content") for row in messages if row.get("role") == "user"]
            assistant_text = [row.get("content") for row in messages if row.get("role") == "assistant"]
            if not any(
                isinstance(text, str) and "/workspace/result.txt" in text and "exactly" in text
                for text in user_text
            ):
                return self._reject()
            if self.matched == 1 and (
                len(user_text) < 2
                or json.dumps(_COMMAND) not in " ".join(text for text in assistant_text if isinstance(text, str))
            ):
                return self._reject()
            response = _RESPONSES[self.matched]
            self.matched += 1
            return 200, {
                "id": f"fixture-reply-{self.matched}", "object": "chat.completion", "created": 0,
                "model": _MODEL,
                "choices": [{
                    "index": 0, "finish_reason": "stop",
                    "message": {"role": "assistant", "content": json.dumps(response)},
                }],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }

    def _reject(self) -> tuple[int, dict[str, Any]]:
        self.rejected += 1
        return 409, {"error": {"message": "Request does not match the write-ok fixture"}}


def _handler(fixture: WriteOkFixture, access_token: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            if self.headers.get("Authorization") != "Bearer " + access_token:
                self.send_error(401)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 32_000:
                    raise ValueError
                document = json.loads(self.rfile.read(size))
                if not isinstance(document, dict):
                    raise ValueError
            except (ValueError, UnicodeError):
                self.send_error(400, "Invalid fixture request")
                return
            status, body = fixture.answer(document)
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return Handler


def run_fixture_trial(task_dir: Path, data_root: Path) -> dict[str, Any]:
    job_id = "terminus-2-fixture-" + uuid4().hex[:12]
    fixture = WriteOkFixture()
    token = "fixture-" + uuid4().hex
    env = {
        **os.environ, "OPENAI_API_KEY": token, "HARBOR_TELEMETRY": "0",
        "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    }
    with ThreadingHTTPServer(("127.0.0.1", 0), _handler(fixture, token)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            trial, exit_code, observation = run_terminus_trial(
                task_dir, data_root, job_id, env, "openai/" + _MODEL, f"http://127.0.0.1:{port}/v1",
                "--ak", 'model_info={"max_input_tokens":8192,"max_output_tokens":256}',
            )
        finally:
            server.shutdown()
            thread.join()
    result = import_harbor(
        trial, data_root, experiment_id="harbor-fixture",
        offline_fixture={"matched": fixture.matched, "rejected": fixture.rejected, "expected": len(_RESPONSES)},
        runtime=observation,
    )
    return {**result, "harbor_job_id": job_id, "harbor_exit_code": exit_code}
