import unittest

from agent_runtime_toolkits.collectors.lifecycle import MemorySeries
from agent_runtime_toolkits.collectors.tools import tool_pipeline


def span(phase, start, end, **fields):
    return dict(phase=phase, start_mono_ns=start, end_mono_ns=end, **fields)


class ToolTests(unittest.TestCase):
    def test_inventory_parallel_and_skipped(self):
        events = [span("tool_register", 0, 4, tool_count=6),
                  span("tool_dispatch", 5, 30, invocation_id="a"),
                  span("tool_execute", 8, 26, invocation_id="a", tool="x", backend="mcp_stdio", tool_call_id="1"),
                  span("tool_backend", 9, 18, invocation_id="a"),
                  span("tool_backend", 15, 25, invocation_id="a"),
                  span("tool_execute", 17, None, invocation_id="b", tool="x", tool_call_id="1"),
                  span("tool_skipped", 24, 24, invocation_id="c"),
                  span("tool_store", 31, 32)]
        report = tool_pipeline(events, MemorySeries())
        first, second, third = report["invocations"]
        self.assertEqual(report["inventory"][0]["count"], 6)
        self.assertEqual(first["stage_ns"]["tool_backend"], 16)
        self.assertEqual(first["stage_ns"]["tool_dispatch"], 25)
        self.assertTrue(first["first_observed"])
        self.assertFalse(second["first_observed"])
        self.assertIsNone(second["stage_ns"]["tool_execute"])
        self.assertFalse(third["executed"])
        self.assertEqual(report["unlinked_spans"], 1)
        with self.assertRaises(ValueError):
            tool_pipeline(events + [events[2]], MemorySeries())

    def test_existing_events_do_not_charge_batch_format_per_tool(self):
        events = [span("tool_dispatch", 1, 10, event_id="d"),
                  span("tool_execute", 2, 6, event_id="e"),
                  span("tool_execute", 7, 9, event_id="f"),
                  span("format_observations", 10, 20, event_id="r")]
        calls = [dict(event_id="e", dispatch_event_id="d", observation_event_id="r",
                      docker_exec_id="x", combined_output_bytes=7),
                 dict(event_id="f", observation_event_id="r")]
        report = tool_pipeline(events, MemorySeries(), calls)
        first, second = report["invocations"]
        self.assertEqual(first["backend"], "docker_exec")
        self.assertEqual(first["combined_output_bytes"], 7)
        self.assertEqual(first["stage_ns"]["tool_dispatch"], 9)
        self.assertIsNone(second["stage_ns"]["tool_format"])
        self.assertEqual(report["unlinked_spans"], 1)
