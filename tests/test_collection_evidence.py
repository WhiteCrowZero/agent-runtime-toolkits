"""The evidence must survive packing, missing fields, and failed or ambiguous calls."""

import base64
import io
import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_runtime_toolkits.archive.harness_layout import _verify_fields
from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.archive.streams import open_stream, pack_samples
from agent_runtime_toolkits.collectors.attribution import annotate_memory, link_contexts
from agent_runtime_toolkits.collectors.boundaries import Recorder
from agent_runtime_toolkits.collectors.harness_trace import _read_spans, collect_trace
from agent_runtime_toolkits.collectors.quality import SampleQuality
from agent_runtime_toolkits.replay.steps import check_steps, eligibility
from agent_runtime_toolkits.replay.tool_worker import measure, replay


def action():
    step = dict(
        argv=["cat"],
        cwd="/app",
        env={},
        output_mode="split",
        returncode=0,
        stdin_b64="YQ==",
        stdout_bytes=1,
        stdout_sha256=sha256(b"a").hexdigest(),
        stderr_bytes=0,
        stderr_sha256=sha256(b"").hexdigest(),
    )
    return dict(
        tool="read",
        tool_call_id="call",
        event_id="event",
        turn_id=1,
        request_id="1.1",
        docker_exec_id="exec",
        exec_steps=[step],
    )


class CollectionEvidence(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_zero_disabled_and_permission_failure(self):
        quality = SampleQuality("host", False)
        quality.observe(
            dict(
                processes=[
                    dict(cpu_usec=0, pid_namespace_reason="PermissionError"),
                    dict(cpu_usec=None, cpu_usec_reason="exited"),
                ]
            )
        )
        group = quality.report()["process_fields"]
        _verify_fields(group, 2)
        fields = group["fields"]
        self.assertEqual(fields["cpu_usec"], {"valid": 1, "missing": {"exited": 1}})
        self.assertEqual(fields["pid_namespace"]["missing"], {"PermissionError": 1, "not_reported": 1})
        self.assertEqual(fields["io"]["missing"], {"disabled": 2})
        fields["cpu_usec"]["valid"] = 2
        with self.assertRaises(ArchiveError):
            _verify_fields(group, 2)

    def test_only_full_trees_and_reads_within_window(self):
        path = self.root / "host"
        points = [
            dict(
                t_mono_ns=t,
                read_duration_ns=2,
                skipped_processes=skipped,
                processes=[dict(pss_bytes=n, uss_bytes=n)],
            )
            for t, n, skipped in [(10, 4, 0), (13, 100, 1), (15, 2, 0), (19, 40, 0)]
        ]
        path.write_text("".join(json.dumps(p) + "\n" for p in points))
        events = [
            dict(source="harness_plugin", start_mono_ns=start, end_mono_ns=10, duration_ns=10 - start)
            for start in (0, 3, 6)
        ]
        annotate_memory(events, path, 10)
        full, single, empty = [e["sampled_tree"] for e in events]
        self.assertEqual(full["pss"]["peak_bytes"], 4)
        self.assertEqual(full["uss"]["change_bytes"], -2)
        self.assertIsNone(single["pss"]["change_bytes"])
        self.assertEqual(empty, {"complete_points": 0})

    def test_ambiguous_id_never_claims_retained_content(self):
        calls = [dict(tool_call_id="repeat", event_id=e) for e in ("1", "2")]
        events = [dict(event_id=e, end_mono_ns=20) for e in ("1", "2")]
        contexts = [dict(event_id="3", _tool_inputs=[["repeat", 12]])]
        link_contexts(contexts, calls, events + [dict(event_id="3", start_mono_ns=30)])
        self.assertTrue(all(c["next_context_bytes_reason"] == "ambiguous" for c in calls))
        self.assertNotIn("_tool_inputs", contexts[0])

    def test_normalized_usage_is_not_provider_zero(self):
        archive = RunArchive.create(self.root, "test", [])
        recorder = Recorder(self.root / "observer.jsonl", "harness_plugin")
        for semantics in ("sdk_normalized", "reported"):
            with recorder.span("model_request", usage_semantics=semantics, cached_tokens=0):
                pass
        result = collect_trace(archive, "fixture", self.root, "", [], [])
        fields = result["field_quality"]["request"]["fields"]
        self.assertEqual(fields["cached_tokens"], {"valid": 1, "missing": {"sdk_zero_or_missing": 1}})

    def test_pack_rejects_shadow_stream_and_changed_evidence(self):
        archive = RunArchive.create(self.root, "test", [])
        archive.transition("finalizing")
        path = archive.path / "system.jsonl"
        raw = b'{"seq":1}\n{"seq":2}\n'
        path.write_bytes(raw)
        sizes = pack_samples(archive.path, "test")
        self.assertEqual(sizes["files"][path.name]["raw_bytes"], len(raw))
        with open_stream(path) as stream:
            self.assertEqual(stream.readlines(), raw.splitlines(keepends=True))
        path.write_bytes(raw)
        with self.assertRaises(ValueError):
            open_stream(path)
        path.unlink()
        archive.write_bytes("collector.jsonl", b"")
        for name in ("inputs", "config.resolved", "result", "environment"):
            archive.write_json(name + ".json", {})
        archive.write_bytes("instances/test/trace/tool-calls.jsonl", b"[]")
        archive.seal(
            tuple(
                p.relative_to(archive.path).as_posix()
                for p in archive.path.rglob("*")
                if p.is_file() and p.name != "manifest.json"
            )
        )
        archive.verify()
        for name in ("instances/test/trace/tool-calls.jsonl", "system.jsonl.gz"):
            target = archive.path / name
            data = target.read_bytes()
            target.write_bytes(data[:-1])
            with self.assertRaisesRegex(ArchiveError, "digest"):
                archive.verify()
            target.write_bytes(data)

    def test_secret_in_stdin_or_command_makes_replay_unavailable(self):
        path = self.root / "observer.jsonl"
        call = action()
        step = call["exec_steps"][0]
        step.update(argv=["echo", "dummy"], stdin_b64=base64.b64encode(b"contains session-key").decode())
        path.write_text(json.dumps(dict(call, start_ns=10)))
        (cleaned,) = _read_spans(path, ("dummy", "session-key"), [])
        self.assertNotIn("dummy", str(cleaned))
        self.assertNotIn(step["stdin_b64"], str(cleaned))
        self.assertEqual(check_steps(cleaned), "redacted")

    def test_reject_incomplete_or_concurrent(self):
        call = action()
        self.assertIsNone(check_steps(call))
        for key, value in (
            ("cwd", "relative"),
            ("env", {"k=": "x"}),
            ("stdin_b64", "bad!"),
            ("returncode", None),
            ("timeout_s", 0),
            ("stdout_sha256", ""),
        ):
            bad = action()
            bad["exec_steps"][0][key] = value
            self.assertIsNotNone(check_steps(bad))
        bad = action()
        del bad["exec_steps"][0]["stdin_b64"]
        self.assertEqual(check_steps(bad), "missing_stdin")
        event = dict(start_mono_ns=10, end_mono_ns=20, duration_ns=10)
        self.assertIn("open_or_concurrent_execution", eligibility([call, call], [event, event]))
        self.assertIn("interrupted", eligibility([call], [dict(event, status="timeout")]))
        self.assertTrue(eligibility([], []))

    def test_preserve_raw_bytes_and_mini_text_semantics(self):
        payload = b"1\r\n\xff"
        for text, expected in [(False, payload), (True, "1\n\ufffd".encode())]:
            measured = measure(io.BytesIO(payload), "output", text)
            self.assertEqual(
                measured, dict(output_bytes=len(expected), output_sha256=sha256(expected).hexdigest())
            )

    @patch("agent_runtime_toolkits.replay.tool_worker.execute")
    def test_first_output_divergence_stops_before_write(self, execute):
        call = action()
        call["exec_steps"] *= 2
        receipt = dict(executions=0, error=None)
        execute.return_value = dict(returncode=0, stdout_sha256=sha256(b"b").hexdigest())
        self.assertFalse(replay("container", call, 10, receipt))
        execute.assert_called_once()
        self.assertEqual(receipt["fields"], ["stdout_sha256"])
        self.assertEqual(receipt["step"], 1)
        self.assertEqual(receipt["event_id"], call["event_id"])
