import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.boundaries import Recorder, byte_count, context_size
from agent_runtime_toolkits.collectors.docker_exec import DockerExecMonitor
from agent_runtime_toolkits.collectors.harness_trace import collect_trace, _link_samples, _normalize
from agent_runtime_toolkits.collectors.process_tree import process_memory


class TraceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.archive = RunArchive.create(self.root, "trace", [{"instance_id": "fixture"}])
        self.instance = self.archive.path / "instances/fixture"
        self.control = self.instance / "control"
        self.control.mkdir(parents=True)
        self.path = self.root / "observer.jsonl"
        self.recorder = Recorder(self.path, "harness_plugin")

    def rows(self, name):
        return [json.loads(line) for line in (self.instance / f"trace/{name}.jsonl").read_text().splitlines()]

    def collect(self, executions=None):
        return collect_trace(self.archive, "fixture", self.root, 's"ecret', executions or [], [])

    def test_process_memory_optional_counters_and_missing_rollup(self):
        folder = self.root / "42"
        folder.mkdir()
        (folder / "status").write_text("RssAnon: 12 kB\nRssFile: 4 kB\nRssShmem: 0 kB\nVmSwap: 1 kB\n")
        sample = process_memory(42, self.root)
        self.assertEqual(sample["rss_file_bytes"], 4096)
        self.assertEqual(sample["rss_anon_bytes"], 12288)
        self.assertIsNone(sample["pss_bytes"])
        self.assertIsNone(sample["uss_bytes"])
        self.assertEqual(sample["swap_source"], "status")
        self.assertEqual(sample["memory_availability"]["smaps_rollup"], "unsupported")
        (folder / "smaps_rollup").write_text("Pss: 10 kB\nPrivate_Clean: 2 kB\nPrivate_Dirty: 6 kB\nSwap: 0 kB\n")
        sample = process_memory(42, self.root)
        self.assertEqual(sample["pss_bytes"], 10240)
        self.assertEqual(sample["uss_bytes"], 8192)
        self.assertEqual(sample["swap_bytes"], 0)
        self.assertEqual(sample["swap_source"], "smaps_rollup")

    def test_context_role_bytes_retries_and_redaction(self):
        messages = [{"role": "user", "content": "中文"}, {"role": "tool", "content": "secret-output"}]
        sizes = context_size(messages)
        self.assertEqual(sizes["context_bytes"], byte_count(messages))
        self.assertEqual(sizes["message_bytes_by_role"]["tool"], byte_count(messages[1]))
        self.assertNotIn("secret-output", str(sizes))
        self.recorder.turn = 1
        with self.recorder.span("model_turn"):
            for attempt in [1, 2]:
                self.recorder.request_id = f"1.{attempt}"
                with self.recorder.span("context_measure", **sizes):
                    pass
                try:
                    with self.recorder.span("model_request", attempt=attempt) as data:
                        if attempt == 1:
                            raise TimeoutError("secret-output")
                        data.update(prompt_tokens=17, cached_tokens=0, provider_request_id='s"ecret')
                except TimeoutError:
                    pass
        trace = self.collect()
        self.assertEqual(trace["model_turn_count"], 1)
        self.assertEqual(trace["model_request_count"], 2)
        self.assertEqual(trace["context_snapshot_count"], 2)
        requests = self.rows("model-requests")
        events = {e["event_id"]: e for e in self.rows("events")}
        failed = events[requests[0]["event_id"]]
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["error_type"], "TimeoutError")
        self.assertEqual(failed["parent_event_id"], next(iter(events)))
        self.assertEqual(requests[1]["provider_request_id"], "[REDACTED]")
        self.assertNotIn("secret-output", str(events))
        contexts = self.rows("context-snapshots")
        usage = {r["request_id"]: r.get("prompt_tokens") for r in requests}
        self.assertEqual([usage[c["request_id"]] for c in contexts], [None, 17])
        for row in requests + contexts:
            self.assertFalse({"status", "source_ref", "error_type", "duration_ns", "origin_t"} & row.keys())
            self.assertFalse({"attempt", "prompt_tokens", "context_bytes", "message_count"} &
                             events[row["event_id"]].keys())
        for context in contexts:
            self.assertFalse({"prompt_tokens", "cached_tokens", "attempt"} & context.keys())
            self.assertEqual(context["context_bytes"], sizes["context_bytes"])

    def test_unmatched_observation_does_not_disappear_or_create_a_call(self):
        with self.recorder.span("tool_execute", tool_call_id="ran", command_bytes=6):
            pass
        with self.recorder.span("format_observations") as result:
            result["observations"] = [{"tool_call_id": "ran", "observation_bytes": 8},
                                      {"tool_call_id": "skipped", "placeholder": True}]
        self.collect()
        call, = self.rows("tool-calls")
        event, formatted = self.rows("events")
        self.assertEqual(call["observation_bytes"], 8)
        self.assertEqual(call["observation_event_id"], formatted["event_id"])
        self.assertNotIn("command_bytes", event)
        self.assertNotIn("observations", formatted)
        self.assertEqual(formatted["unmatched_observations"], [{"tool_call_id": "skipped", "placeholder": True}])

    def test_request_cutoff_distinguishes_unknown_end_from_observed_progress(self):
        with self.recorder.span("model_request", streaming=True):
            self.recorder.progress(first_content_ns=12, first_content_event="thinking_delta", last_content_ns=77)
        lines = self.path.read_text().splitlines()
        start = json.loads(lines[0])["start_ns"]
        self.path.write_text("\n".join(lines[:-1]) + "\n")
        trace = collect_trace(self.archive, "fixture", self.root, "", [], [],
                              finished_ns=start + 100, execution="timeout")
        self.assertEqual(trace["interrupted_model_requests"], 1)
        self.assertEqual(trace["open_intervals"], 0)
        event, = self.rows("events")
        self.assertEqual(event["timing_quality"], "runner_cutoff")
        self.assertEqual(event["end_mono_ns"] - event["start_mono_ns"], 100)
        self.assertIsNone(event["origin_t"]["end_ns"])
        self.assertIsNone(event["duration_ns"])
        self.assertIsNone(trace["phase_union_ns"]["model_request"])
        request, = self.rows("model-requests")
        self.assertEqual(request["first_content_event"], "thinking_delta")
        self.assertEqual(request["last_content_ns"], 77)
        self.assertEqual(request["stop_reason"], "timeout")

    def test_interruption_keeps_start_and_marks_incomplete(self):
        with self.recorder.span("tool_execute", tool_call_id="t"):
            pass
        self.path.write_text(self.path.read_text().splitlines()[0] + '\n{"invalid":')
        coverage = self.collect()
        self.assertIn("invalid_boundary", coverage["issues"])
        self.assertIn("missing_tool_snapshots", coverage["issues"])
        self.assertEqual(coverage["open_intervals"], 1)
        call, = self.rows("tool-calls")
        event, = self.rows("events")
        self.assertEqual(call["event_id"], event["event_id"])
        self.assertIsNone(event["duration_ns"])
        self.assertEqual(event["status"], "incomplete")
        self.assertIsNone(event["end_mono_ns"])

    def test_docker_exec_stream_omits_command_and_works_without_model_plugin(self):
        container = "b" * 64
        key = "a" * 64
        lines = [json.dumps({"Actor": {"ID": container, "Attributes": {"execID": key, "exitCode": "9"}},
                             "Action": action, "timeNano": 100 + i}) for i, action in enumerate(
                                 ["exec_start: bash -c private-command", "exec_die"])]
        with patch("agent_runtime_toolkits.collectors.docker_exec.subprocess.Popen") as popen:
            popen.return_value.stdout = io.BytesIO("\n".join(lines).encode())
            popen.return_value.poll.return_value = None
            monitor = DockerExecMonitor(container, 1)
            executions = monitor.stop()
        self.assertEqual(monitor.issues, set())
        self.assertEqual(self.collect(executions)["docker_exec_count"], 1)
        event, = self.rows("events")
        self.assertEqual(event["duration_ns"], 1)
        self.assertEqual(event["returncode"], 9)
        self.assertEqual(event["timing_quality"], "utc_mapped")
        self.assertNotIn("private-command", str(event))
        self.assertIsNone(event["tool_call_id"])

    def test_sample_alignment_preserves_missing_and_real_zero(self):
        calls = [{}, {}, {}]
        events = [{"start_mono_ns": i, "end_mono_ns": i + 2, "duration_ns": 2} for i in [0, 5, 9]]
        path = self.control / "samples.raw.jsonl"
        path.write_text("".join(json.dumps({"t_utc_ns": 100 + i, "processes": [{"pid": pid}]}) + "\n"
                                for i, pid in [(1, 1), (6, 2)]))
        _link_samples(calls, events, path, 100, [], 1)
        self.assertEqual([c["periodic_sample_lines"] for c in calls], [[1], [2], []])
        self.assertEqual([c["samples_with_extra_process"] for c in calls], [0, 1, 0])
        self.assertEqual(_normalize({"source": "runner", "start_ns": 103, "end_ns": 203},
                                    {"t_mono_ns": 100}, 500)["start_mono_ns"], 3)

    def test_truncated_host_record_keeps_other_samples_and_model_events(self):
        valid = {"skipped_processes": 0, "processes": [{"pid": 123}]}
        (self.control / "host-samples.jsonl").write_text(json.dumps(valid) + '\n{"interrupted":')
        with self.recorder.span("model_request", attempt=1):
            pass
        trace = self.collect()
        self.assertEqual(trace["host_process_observations"], 1)
        self.assertIn("invalid_host_record", trace["issues"])
        self.assertEqual(len(self.rows("model-requests")), 1)
