from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.model import ModelConfig
from agent_runtime_toolkits.replay.chat import (
    ChatSession,
    check_response,
    digest,
    initial_state,
)
from agent_runtime_toolkits.tasks import Task

MODEL = ModelConfig("fixture", "openai", "http://127.0.0.1:1", 1, 1, "env")
FRAMES = [
    {"delay_ns": 0, "body": 'data: {"choices":[{"finish_reason":"stop"}]}\n\n'},
    {"delay_ns": 1, "body": "data: [DONE]\n\n"},
]


class ReplayTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.task = Task(SimpleNamespace(harness_id="pi"), "prompt", {"fixture": True})
        self.archive = RunArchive.create(self.root, "test", [])
        self.request = {"model": "fixture", "messages": [{"role": "tool", "content": "OK"}]}
        self.entry = dict(request_sha256=digest(self.request), streaming=True, frames=FRAMES)

    def test_identity_is_content_based(self):
        original = initial_state(self.task, self.workspace)
        self.assertNotEqual(original, initial_state(replace(self.task, instruction="changed"), self.workspace))
        (self.workspace / "a").write_bytes(b"one")
        first = initial_state(self.task, self.workspace)
        (self.workspace / "a").write_bytes(b"two")
        self.assertNotEqual(first, initial_state(self.task, self.workspace))

    def test_changed_tool_output_and_extra_turn_do_not_forward(self):
        for key, hits in [
            (digest(dict(self.request, messages=[{"role": "tool", "content": "bad"}])), 0),
            (digest(self.request), 1),
        ]:
            session = ChatSession("replay", "test/ref")
            session.entries = [self.entry]
            session.hits = hits
            with patch.object(session, "forward") as forward, self.assertRaises(ValueError):
                session.match(key)
            forward.assert_not_called()
            self.assertEqual(session.finish(self.archive, True), "mismatch")
            self.assertEqual(self.archive._read_json("replay/receipt.json")["upstream_requests"], 0)

    def test_consumption_and_canonical_json(self):
        session = ChatSession("replay", "test/ref")
        session.entries = [self.entry]
        self.assertEqual(session.match(digest(dict(reversed(list(self.request.items()))))), FRAMES)
        self.assertEqual(session.finish(self.archive, True), "mismatch")
        second = ChatSession("replay", "test/ref")
        second.entries = [self.entry]
        second.hits = 1
        self.assertEqual(second.finish(self.archive, True), "matched")

    def test_reject_incomplete_or_error_stream(self):
        check_response(FRAMES, True)
        for frames in ([], FRAMES[:-1], FRAMES[1:], [{"body": 'data: {"error":true}'}] + FRAMES):
            with self.assertRaises(ValueError):
                check_response(frames, True)
        with self.assertRaises(ValueError):
            check_response([{"body": '{"error":"rejected"}'}], False)

    def test_bad_recording_preserves_failure_receipt(self):
        replay = ChatSession("replay", self.archive.reference)
        current = RunArchive.create(self.root, "test", [])
        with self.assertRaisesRegex(ConfigError, "Missing or corrupt"):
            replay.start(
                current,
                MODEL,
                "fake",
                self.task,
                self.workspace,
                SimpleNamespace(version="1"),
                SimpleNamespace(id="image"),
            )
        self.assertEqual(replay.finish(current, False), "mismatch")
        receipt = current._read_json("replay/receipt.json")
        self.assertEqual(receipt["error"], "invalid_recording_archive")
        self.assertEqual(receipt["upstream_requests"], 0)

    def test_mismatched_identity_cannot_start(self):
        old = self.archive
        old.transition("preparing")
        old.transition("finalizing")
        for name in ("inputs.json", "environment.json", "config.resolved.json"):
            old.write_json(name, {})
        old.write_json("result.json", dict(execution_status="completed", validation_status="passed"))
        old.write_json(
            "replay/chat.json",
            dict(schema_version=1, identity={"model": "other"}, entries=[self.entry], complete=True),
        )
        old.write_bytes("collector.jsonl", b"")
        old.seal(
            tuple(
                str(p.relative_to(old.path))
                for p in old.path.rglob("*")
                if p.is_file() and p.name != "manifest.json"
            )
        )
        replay = ChatSession("replay", old.reference)
        with self.assertRaises(ConfigError):
            replay.start(
                RunArchive.create(self.root, "test", []),
                MODEL,
                "fake",
                self.task,
                self.workspace,
                SimpleNamespace(version="1"),
                SimpleNamespace(id="image"),
            )
        self.assertEqual(replay.upstream, 0)

    def test_http_matching_and_timed_emission_without_upstream(self):
        import json
        from io import BytesIO

        from agent_runtime_toolkits.replay.chat import _Handler

        def send(session, request):
            payload = json.dumps(request).encode()
            handler = object.__new__(_Handler)
            handler.connection = SimpleNamespace(settimeout=lambda _: None)
            handler.server = SimpleNamespace(session=session)
            handler.path = "/v1/chat/completions"
            handler.headers = {"Authorization": "Bearer " + session.token, "Content-Length": len(payload)}
            handler.rfile, handler.wfile = BytesIO(payload), BytesIO()
            handler.headers_for = lambda _: None
            handler.send_error = lambda code, reason: self.assertEqual(code, 400)
            handler.do_POST()
            return handler.wfile.getvalue()

        session = ChatSession("replay", "test/ref", "recorded")
        request = dict(self.request, stream=True)
        session.entries = [dict(self.entry, request_sha256=digest(request))]
        with patch("agent_runtime_toolkits.replay.chat.build_opener") as opener:
            self.assertEqual(send(session, request), "".join(f["body"] for f in FRAMES).encode())
            self.assertEqual(session.hits, 1)
            self.assertEqual(send(session, request), b"")
            self.assertEqual(session.finish(self.archive, True), "mismatch")
            opener.assert_not_called()
