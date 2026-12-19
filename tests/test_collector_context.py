import unittest

from agent_runtime_toolkits.collectors.analyze import analyze
from agent_runtime_toolkits.collectors.lifecycle import MemorySeries


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.memory = MemorySeries()
        self.memory.metric = "rss_bytes"
        self.memory.starts = [5, 9, 15, 19, 25, 29]
        self.memory.ends = [6, 10, 16, 20, 26, 30]
        self.memory.values = [10, 21, 31, 29, 28, 29]
        self.call = dict(phase="tool_execute", event_id="e", tool_call_id="k",
                         start_mono_ns=1, end_mono_ns=4, combined_output_bytes=10)
        self.context = dict(phase="context_measure", start_mono_ns=10, end_mono_ns=11,
                            tool_inputs=[["k", 8]], context_bytes=50)

    def report(self, *rows):
        return analyze([self.call, *rows], self.memory)["context_memory"]

    def test_repeated_content_and_real_memory(self):
        second = dict(self.context, start_mono_ns=20, end_mono_ns=21, context_bytes=100)
        report = self.report(second, self.context, dict(self.context, model_role="user"),
                             dict(self.context, session_id="other"),
                             dict(phase="context_compact", start_mono_ns=22, end_mono_ns=31,
                                  before_bytes=100, after_bytes=35))
        link, = report["tool_links"]
        self.assertEqual(link["context_multiplier"], 1.6)
        self.assertEqual(link["post_execution_memory"]["change_bytes"], 11)
        self.assertEqual(len(link["appearances"]), 2)
        self.assertEqual(report["contexts"][-1]["context_delta_bytes"], 50)
        self.assertEqual(report["contexts"][-1]["since_previous_context"]["peak_bytes"], 31)
        self.assertEqual(report["compression"][0]["memory"]["points"], 2)

    def test_ambiguous_missing_zero(self):
        report = self.report(self.context, dict(self.call, event_id="e2"))
        self.assertEqual(report["linked_executions"], 0)
        self.assertEqual(report["tool_links"][0]["reason"], "ambiguous_call_id")
        report = self.report(dict(self.context, tool_inputs=[["k", 8], ["k", 8]]))
        self.assertIsNone(report["tool_links"][0]["linked_bytes"])
        self.assertEqual(report["tool_links"][0]["ambiguous_contexts"], 1)
        self.call["combined_output_bytes"] = 0
        link = self.report(dict(self.context, tool_inputs=[["k", 0]]))["tool_links"][0]
        self.assertEqual(link["linked_bytes"], 0)
        self.assertIsNone(link["context_multiplier"])
        report = self.report(dict(self.context, end_mono_ns=None))
        self.assertEqual(report["missing_inventories"], 1)
        self.assertEqual(report["linked_executions"], 0)


class ArchiveJoinTests(unittest.TestCase):
    def test_recompute_from_archive_and_detect_changed_count(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from agent_runtime_toolkits.archive.harness_layout import verify_analysis
        from agent_runtime_toolkits.archive.store import RunArchive, ArchiveError
        from agent_runtime_toolkits.collectors.boundaries import Recorder
        from agent_runtime_toolkits.collectors.harness_trace import collect_trace

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = RunArchive.create(root, "join", [{"instance_id": "test"}])
            folder = archive.path / "instances/test"
            (folder/"control").mkdir(parents=True)
            recorder = Recorder(root/"observer.jsonl", "harness_plugin")
            with recorder.span("tool_register", tool_count=7):
                pass
            with recorder.span("tool_dispatch", tool_call_id="x"):
                with recorder.span("tool_execute", tool_call_id="x", combined_output_bytes=5):
                    pass
            for index in range(2):
                recorder.request_id = str(index)
                with recorder.span("context_measure", message_count=1, context_bytes=33, _tool_inputs=[["x", 3]]):
                    pass
            trace = collect_trace(archive, "test", root, "", [], [])
            verify_analysis(folder, trace)
            path = folder/"trace/context-memory.json"
            data = json.loads(path.read_bytes())
            self.assertEqual(data["tool_links"][0]["context_multiplier"], 1.2)
            data["tool_links"][0]["linked_bytes"] = 7
            path.write_text(json.dumps(data))
            with self.assertRaises(ArchiveError):
                verify_analysis(folder, trace)
