"""Lightweight, stdlib-only boundary recorder for project-owned Harness plugins."""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import resource
from pathlib import Path
import time
from uuid import uuid4


def byte_count(value) -> int:
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(value.encode("utf-8", errors="replace"))


def context_size(messages: list[dict]) -> dict:
    """Measure the prepared list without creating another complete context in memory."""
    counts, sizes, tools = {}, {}, []
    for message in messages:
        role = message.get("role")
        if role not in {"system", "developer", "user", "assistant", "tool"}:
            role = "other"
        if role == "tool" and message.get("tool_call_id") and message.get("content") is not None:
            tools.append([message["tool_call_id"], byte_count(message["content"])])
        counts[role] = counts.get(role, 0) + 1
        sizes[role] = sizes.get(role, 0) + byte_count(message)
    return {
        "_tool_inputs": tools, "message_count": len(messages), "message_count_by_role": counts,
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
        deadline = time.monotonic() + int(os.getenv("ART_SNAPSHOT_WAIT_MS", "100")) / 1000
        result = Path(directory) / path.with_suffix(".json").name
        while time.monotonic() < deadline:
            if result.is_file():
                return result.name
            time.sleep(0.001)
        path.unlink(missing_ok=True)
        # The sampler publishes atomically before deleting the request.
        if result.is_file():
            return result.name
    except OSError:
        pass
    return None


def resident_bytes():
    # Linux process RSS is cheaper to read at every boundary than a full smaps walk.
    try:
        with open("/proc/self/statm", "rb") as stat:
            return int(stat.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def counters():
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return dict(user_cpu_us=round(usage.ru_utime * 1e6), system_cpu_us=round(usage.ru_stime * 1e6),
                minor_faults=usage.ru_minflt, major_faults=usage.ru_majflt,
                voluntary_switches=usage.ru_nvcsw, involuntary_switches=usage.ru_nivcsw)


class Recorder:
    """Append start/end records separately so a killed process leaves an open interval."""

    def __init__(self, path: Path | None, source: str):
        self.path = path
        self.source = source
        self._current = ContextVar("current_span", default=None)
        self.turn = 0
        self.request_id = None
        self.attempt = 0

    def _emit(self, data):
        if self.path:
            try:
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(data, allow_nan=False) + "\n")
            except (OSError, ValueError, TypeError):
                # Observation cannot change the result of an agent operation.
                pass

    def progress(self, **fields):
        key = self._current.get()
        if key:
            self._emit({"event_id": key, **fields})

    @contextmanager
    def span(self, phase: str, **fields):
        if self.path is None:
            yield {"status": "ok"}
            return
        key = uuid4().hex
        rss = resident_bytes()
        initial = counters()
        self._emit({"event_id": key, "phase": phase, "source": self.source,
                    "parent_event_id": self._current.get(),
                    "turn_id": self.turn or None, "request_id": self.request_id,
                    "start_ns": time.monotonic_ns(), "process_rss_start_bytes": rss, **fields})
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
            usage = {k: v-initial[k] for k, v in counters().items()}
            self._emit({"event_id": key, "end_ns": end, "process_delta": usage,
                        "process_rss_end_bytes": resident_bytes(), **result})


# Mini's model and environment run in the same, serial Harness process.
observer = Recorder(Path(os.environ["ART_BOUNDARIES"]) if os.getenv("ART_BOUNDARIES") else None, "harness_plugin")
