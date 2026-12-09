"""Strict Codex Responses matching with limited run-generated fields."""

from collections.abc import Iterator
import json
import re


_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_METADATA_IDS = (
    "session_id", "thread_id", "turn_id", "root_turn_id", "installation_id", "context_window_id", "window_id",
)
_TOP_LEVEL_IDS = {
    "session_id": _UUID, "thread_id": _UUID, "turn_id": _UUID, "root_turn_id": _UUID,
    "x-codex-installation-id": _UUID, "x-codex-window-id": _UUID + r":0",
}
_TURN_FIELDS = re.compile(
    r'"(?:' + "|".join(_METADATA_IDS) + r')":"(' + _UUID + r')(?::0)?"'
    r'|"turn_started_at_unix_ms":([0-9]{13})(?=[,}])'
)
_EXEC_OUTPUT = re.compile(r"\AChunk ID: ([0-9a-f]{6})\nWall time: ([0-9]+\.[0-9]+) seconds\n")
_ENV_DATE = re.compile(r"(?m)^  <current_date>([0-9]{4}-[0-9]{2}-[0-9]{2})</current_date>$")


def _patch_values(text: str, fields: Iterator[tuple[int, int, str]]) -> str:
    """Quote the full recorded string around each explicitly variable span."""
    spans = list(fields)
    if not spans:
        return text
    parts = ["${json-unit.regex}"]
    offset = 0
    # JsonUnit parses the placeholder before compiling its Java regex.
    # Keep the pattern on one line while matching literal line endings.
    def literal(value: str) -> str:
        return re.escape(value).replace("\\\n", r"\n").replace("\\\r", r"\r").replace("\\\t", r"\t")

    for start, end, pattern in spans:
        parts.extend((literal(text[offset:start]), pattern))
        offset = end
    parts.append(literal(text[offset:]))
    return "".join(parts)


def codex_request_pattern(body: dict) -> str:
    if re.fullmatch(_UUID, body.get("prompt_cache_key", "")):
        body["prompt_cache_key"] = "${json-unit.regex}" + _UUID
    metadata = body.get("client_metadata", {})
    for key, pattern in _TOP_LEVEL_IDS.items():
        if re.fullmatch(pattern, metadata.get(key, "")):
            metadata[key] = "${json-unit.regex}" + pattern
    turn = metadata.get("x-codex-turn-metadata")
    if isinstance(turn, str):
        metadata["x-codex-turn-metadata"] = _patch_values(turn, (
            (*match.span(1), _UUID) if match.group(1) else (*match.span(2), r"[0-9]{13}")
            for match in _TURN_FIELDS.finditer(turn)
        ))
    exec_calls = {
        item["call_id"] for item in body.get("input", [])
        if item.get("type") == "function_call" and item.get("name") in ("exec_command", "write_stdin")
    }
    for item in body.get("input", []):
        if item.get("type") == "function_call_output":
            if re.fullmatch("fco_" + _UUID, item.get("id", "")):
                item["id"] = "${json-unit.regex}fco_" + _UUID
            output = item.get("output")
            if item.get("call_id") in exec_calls and isinstance(output, str) and (match := _EXEC_OUTPUT.match(output)):
                item["output"] = _patch_values(output, iter((
                    (*match.span(1), r"[0-9a-f]{6}"), (*match.span(2), r"[0-9]+\.[0-9]+"),
                )))
        elif item.get("type") == "message" and re.fullmatch("msg_" + _UUID, item.get("id", "")):
            item["id"] = "${json-unit.regex}msg_" + _UUID
        if item.get("type") == "message" and item.get("role") == "user":
            for content in item.get("content", []):
                text = content.get("text", "")
                if text.startswith("<environment_context>\n") and text.rstrip().endswith("</environment_context>"):
                    content["text"] = _patch_values(text, (
                        (*match.span(1), r"[0-9]{4}-[0-9]{2}-[0-9]{2}") for match in _ENV_DATE.finditer(text)
                    ))
    return json.dumps(body, ensure_ascii=False, sort_keys=True)
