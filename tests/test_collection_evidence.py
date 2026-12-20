"""The evidence must survive missing fields and failed or ambiguous calls."""

import base64
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_runtime_toolkits.archive.harness_layout import _verify_fields
from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.collectors.attribution import annotate_memory, link_contexts
from agent_runtime_toolkits.collectors.boundaries import Recorder
from agent_runtime_toolkits.collectors.harness_trace import _read_spans, collect_trace
from agent_runtime_toolkits.collectors.quality import SampleQuality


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

    def test_redact_stdin_and_command(self):
        path = self.root / "observer.jsonl"
        call = {"event_id": "event", "exec_steps": [{}]}
        step = call["exec_steps"][0]
        step.update(argv=["echo", "dummy"], stdin_b64=base64.b64encode(b"contains session-key").decode())
        path.write_text(json.dumps(dict(call, start_ns=10)))
        (cleaned,) = _read_spans(path, ("dummy", "session-key"), [])
        self.assertNotIn("dummy", str(cleaned))
        self.assertNotIn(step["stdin_b64"], str(cleaned))
