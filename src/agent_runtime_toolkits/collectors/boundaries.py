"""Lightweight, stdlib-only boundary recorder for project-owned Harness plugins."""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import time
from uuid import uuid4


def byte_count(value) -> int:
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(value.encode("utf-8", errors="replace"))


def context_size(messages: list[dict]) -> dict:
    """Measure the prepared list without creating another complete context in memory."""
    counts, sizes = {}, {}
    for message in messages:
        role = message.get("role")
        if role not in {"system", "developer", "user", "assistant", "tool"}:
            role = "other"
        counts[role] = counts.get(role, 0) + 1
        sizes[role] = sizes.get(role, 0) + byte_count(message)
    return {
        "message_count": len(messages), "message_count_by_role": counts,
        "message_bytes_by_role": sizes, "context_bytes": sum(sizes.values()) + 2 + max(0, len(messages) - 1),
        "encoding": "compact_json_utf8", "scope": "prepared_messages",
    }


def request_snapshot() -> str | None:
    """Wait briefly for the external sampler. A lost sampler must not stall the task."""
    directory = os.getenv("ART_TOOL_SNAPSHOTS")
    if not directory:
        return None
    path = Path(directory) / "pending" / (uuid4().hex + ".request")
    try:
        if not path.parent.is_dir():
            return None
        path.touch(exist_ok=False)
        deadline = time.monotonic() + 0.1
        result = Path(directory) / path.with_suffix(".json").name
        while time.monotonic() < deadline:
            if result.is_file():
                return result.name
            time.sleep(0.001)
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return None


class Recorder:
    """Append start/end records separately so a killed process leaves an open interval."""

    def __init__(self, path: Path | None, source: str):
        self.path = path
        self.source = source
        self._current = ContextVar("current_span", default=None)
        self.turn = 0
        self.request_id = None

    def _emit(self, data):
        if self.path:
            try:
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(data, allow_nan=False) + "\n")
            except (OSError, ValueError, TypeError):
                # Observation cannot change the result of an agent operation.
                pass

    @contextmanager
    def span(self, phase: str, **fields):
        if self.path is None:
            yield {"status": "ok"}
            return
        key = uuid4().hex
        self._emit({"event_id": key, "phase": phase, "source": self.source,
                    "parent_event_id": self._current.get(),
                    "turn_id": self.turn or None, "request_id": self.request_id,
                    "start_ns": time.monotonic_ns(), **fields})
        token = self._current.set(key)
        result = {"status": "ok"}
        try:
            yield result
        except BaseException as exc:
            if result["status"] == "ok":
                result.update(status="error", error_type=type(exc).__name__)
            raise
        finally:
            end = time.monotonic_ns()
            self._current.reset(token)
            self._emit({"event_id": key, "end_ns": end, **result})


# Mini's model and environment run in the same, serial Harness process.
observer = Recorder(Path(os.environ["ART_BOUNDARIES"]) if os.getenv("ART_BOUNDARIES") else None, "harness_plugin")
