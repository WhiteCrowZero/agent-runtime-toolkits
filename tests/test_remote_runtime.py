import http.client
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_remote
from agent_runtime_toolkits.edge.runner import HARNESSES


def gateway():
    case = test_remote.Proxy()
    case.setUp()
    model = SimpleNamespace(base_url="https://model.invalid/v1", input_per_million=1, output_per_million=1)
    case.run.host.provider = (model, "dummy")
    return case


@patch("agent_runtime_toolkits.remote.stream.sleep")
class RetryTests(unittest.TestCase):
    def test_retry_before_first_block_all_harnesses(self, sleep):
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                g = gateway()
                g.run.h = harness
                if harness == "dsh":
                    g.run.plan["dsh"] = dict(reasoning_effort="high", thinking_format="openai")
                    g.raw = json.dumps(dict(json.loads(g.raw), reasoning_effort="high")).encode()
                busy = SimpleNamespace(status=503, headers=g.headers, close=lambda: None)
                g.conn.getresponse.side_effect = [http.client.RemoteDisconnected(), busy, g.response, g.response]
                g.response.read1.side_effect = [TimeoutError(), g.first + g.last, b""]
                self.assertTrue(g.send()["ok"])
                self.assertEqual([(r["turn_id"], r["attempt"]) for r in g.run.requests],
                                 [(1, 1), (1, 2), (1, 3), (1, 4)])
                g.handler.send_response.assert_called_once_with(200)
                self.assertTrue(all(not r["proxy"] for r in g.run.requests))

    def test_exhaustion_blocks_native_retry(self, sleep):
        g = gateway()
        g.conn.getresponse.side_effect = TimeoutError()
        self.assertFalse(g.send()["ok"])
        g.send()
        self.assertEqual(g.conn.request.call_count, 4)

    def test_no_replay_of_partial_completion_or_auth_failure(self, sleep):
        g = gateway()
        g.response.read1.side_effect = [g.first, TimeoutError()]
        self.assertFalse(g.send()["ok"])
        g.conn.request.assert_called_once()
        g = gateway()
        g.response.status = 401
        g.response.read1.side_effect = [b"denied", b""]
        self.assertFalse(g.send()["ok"])
        self.assertTrue(g.run.host.paused)
        g.conn.request.assert_called_once()


class TerminalTests(unittest.TestCase):
    def test_claw_runtime_settings(self):
        import tempfile
        import tomllib
        from pathlib import Path
        from agent_runtime_toolkits.edge.native import zero, pico

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = dict(url="http://localhost", model="demo", prompt="hello")
            zero(root, root, cfg, {})
            data = tomllib.loads((root / ".zeroclaw/config.toml").read_text())
            self.assertEqual(data["runtime_profiles"]["edge"]["max_tool_iterations"], 999)
            with patch("socket.socket") as sock:
                sock.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 1234)
                pico(root, root, cfg, {})
            data = json.loads((root / ".picoclaw/config.json").read_text())
            self.assertEqual(data["agents"]["defaults"]["max_tool_iterations"], 999)

    def test_full_description_on_wire(self):
        g = gateway()
        g.run.h = "zeroclaw"
        g.run.description = "x" * 12000 + "last_tool"
        desc = '<mcp-tool-description server="edge">x...</mcp-tool-description>'
        fn = dict(name="edge__workload", description=desc)
        g.raw = json.dumps(dict(json.loads(g.raw), tools=[dict(function=fn)])).encode()
        g.response.read1.side_effect = [g.first + g.last, b""]
        row = g.send()
        body = json.loads(g.conn.request.call_args.args[2])
        self.assertEqual(row["input"], body)
        self.assertIn(g.run.description, body["tools"][0]["function"]["description"])

    def test_no_upstream_or_extra_action_after_limit(self):
        from unittest.mock import Mock
        from agent_runtime_toolkits.remote.server import Session
        from agent_runtime_toolkits.remote.stream import relay

        g = gateway()
        session = Session.__new__(Session)
        session.run, session.id, session.tools, session.seen = g.run, "one", [], {}
        session.worker = Mock()
        session.worker.exchange.return_value = dict(ok=True, done=True, termination_reason="step_limit")
        session.call(dict(action="look"), 1)
        self.assertFalse(session.call(dict(action="move"), 2)["ok"])
        session.worker.exchange.assert_called_once()
        self.assertEqual(g.run.termination_reason, "step_limit")
        for names in [["workload"], ["finish", "workload"]]:
            body = dict(model="demo", stream=True, tools=[dict(function=dict(name=n)) for n in names])
            relay(g.handler, g.run, b"", body)
            self.assertIn(b"[DONE]", g.handler.reply.call_args.args[0])
        self.assertEqual(g.run.requests, [])
        g.conn.request.assert_not_called()

    def test_complete_tail_but_missing_intermediate_feedback(self):
        from agent_runtime_toolkits.remote.evidence import assess

        req = dict(request_id="r", start_ns=1, ok=True, input={"messages": []}, dropped_bytes=0)
        tool = dict(request_id="r", tool_call_id="c", invocation_id="i", receipt="x", start_ns=2,
                    end_ns=3, result_bytes=30, observation=dict(image=dict(data="YWJj")))
        args = (dict(model_trace=dict(route="gateway", gateway_capture=True)), {}, [req], [tool], [], [])
        self.assertNotIn("feedback", assess(*args)["collection_issues"])
        self.assertNotIn("visual_feedback", assess(*args)["collection_issues"])
        args[2].append(dict(req, request_id="later", start_ns=4))
        self.assertIn("feedback", assess(*args)["collection_issues"])
        self.assertIn("visual_feedback", assess(*args)["collection_issues"])
