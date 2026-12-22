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
                g.conn.getresponse.side_effect = [http.client.RemoteDisconnected(), busy, g.response]
                g.response.read1.side_effect = [g.first + g.last, b""]
                self.assertTrue(g.send()["ok"])
                self.assertEqual([(r["turn_id"], r["attempt"]) for r in g.run.requests],
                                 [(1, 1), (1, 2), (1, 3)])
                g.handler.send_response.assert_called_once_with(200)
                self.assertTrue(all(not r["proxy"] for r in g.run.requests))

    def test_exhaustion_blocks_native_retry(self, sleep):
        g = gateway()
        g.response.read1.side_effect = TimeoutError()
        self.assertFalse(g.send()["ok"])
        g.send()
        self.assertEqual(g.conn.request.call_count, 3)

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
            cfg = dict(url="http://localhost", model="demo", prompt="hello", context_window=131072)
            zero(root, root, cfg, {})
            data = tomllib.loads((root / ".zeroclaw/config.toml").read_text())
            self.assertEqual(data["providers"]["models"]["custom"]["edge"]["context_window"], 131072)
            self.assertEqual(data["runtime_profiles"]["edge"]["max_tool_iterations"], 999)
            with patch("socket.socket") as sock:
                sock.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 1234)
                pico(root, root, cfg, {})
            data = json.loads((root / ".picoclaw/config.json").read_text())
            self.assertEqual(data["agents"]["defaults"]["max_tool_iterations"], 999)
            self.assertEqual(data["model_list"][0]["model"], "openai/demo")
            root = root / "deepseek"
            root.mkdir()
            with patch("socket.socket") as sock:
                sock.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 1234)
                pico(root, root, dict(cfg, provider_protocol="deepseek", model="deepseek-flash"), {})
            data = json.loads((root / ".picoclaw/config.json").read_text())
            self.assertEqual(data["agents"]["defaults"]["provider"], "deepseek")
            model = data["model_list"][0]
            self.assertEqual(model["model"], "deepseek/deepseek-flash")
            self.assertEqual(model["api_base"], "http://localhost/v1")

    @patch("agent_runtime_toolkits.remote.server.request")
    def test_bridges_use_protocol_from_server_plan(self, request):
        from agent_runtime_toolkits.remote.server import Run

        request.return_value = dict(description="workload", fixture="look", prompt="go", image=None)
        plan = dict(collection=dict(server_metrics=False), model_trace=dict(route="gateway"),
                    profile="real", model="deepseek-flash", provider_protocol="deepseek",
                    routes={"tau2-bench": "http://localhost:18102"})
        host = SimpleNamespace(service_key="test", cfg={"models": {"real": {"gateway_url": "http://localhost/v1"}}})
        run = SimpleNamespace(plan=plan, host=host, h="picoclaw", w="tau2-bench", case="case",
                              id="run", session_url="local", n="retail/5", tool="tool", model="model")
        for run.h in ("picoclaw", "openhands", "oh-my-pi"):
            with self.subTest(harness=run.h):
                cfg = Run.open(run)["cfg"]
                self.assertEqual(cfg["provider_protocol"], "deepseek")
                self.assertEqual(cfg["url"], "http://localhost/model")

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


class DialogueTests(unittest.TestCase):
    def test_text_and_finish_continue_as_native_mcp_for_every_harness(self):
        from agent_runtime_toolkits.remote.evidence import chain
        from agent_runtime_toolkits.remote.server import agent_trace
        from agent_runtime_toolkits.edge.gateway import encode, fixed
        from agent_runtime_toolkits.remote.stream import Events

        for harness, name in zip(HARNESSES, ("workload", "workload", "mcp__edge__workload",
                                             "mcp__edge_workload", "edge__workload", "mcp_edge_workload"),
                                 strict=True):
            with self.subTest(harness=harness):
                g = gateway()
                g.run.h, g.run.w = harness, "tau2-bench"
                names = [name, "finish"] if harness == "openhands" else [name]
                body = dict(model="demo", stream=True, messages=[],
                            tools=[dict(function=dict(name=n)) for n in names])
                if harness == "dsh":
                    g.run.plan["dsh"] = dict(reasoning_effort="high", thinking_format="openai")
                    body["reasoning_effort"] = "high"
                g.raw = encode(body)
                data = b"".join(b"data: " + encode(c) + b"\n\n" for c in fixed(body, "", True))
                g.response.read1.side_effect = [data[:20], data[20:], b"data: [DONE]\n\n", b""]
                row = g.send()
                self.assertTrue(row["ok"])
                self.assertEqual(row["text"] or row["calls"][0]["name"], "finish" if harness == "openhands" else "Done")
                self.assertIsNone(agent_trace([row])["answer"])
                wire = g.handler.wfile.getvalue()
                delivered = Events({"events": 0})
                while wire:
                    size, wire = wire.split(b"\r\n", 1)
                    length = int(size, 16)
                    delivered.feed(wire[:length], 1, 2)
                    wire = wire[length+2:]
                self.assertEqual(delivered.row["finish_reason"], "tool_calls")
                self.assertTrue(delivered.row["done"])
                self.assertEqual(list(delivered.calls.values()), row["delivered_calls"])
                call, = row["delivered_calls"]
                self.assertEqual(call["name"], name)
                action = json.loads(call["arguments"])["action"]
                self.assertEqual(json.loads(action), dict(name="respond", arguments=dict(text="Done")))
                tool = dict(native_id=None, start_ns=3, end_ns=4, receipt="a", action=action)
                chain([row, dict(request_id="next", start_ns=5, feedback=["a"])], [tool])
                self.assertEqual(tool["feedback_request"], "next")
                self.assertEqual(tool["tool_call_id"], call["id"])

    def test_explicit_domain_action_not_rewritten(self):
        from agent_runtime_toolkits.edge.gateway import encode, fixed
        g = gateway()
        g.run.w = "tau2-bench"
        body = dict(model="demo", stream=True, messages=[], tools=[dict(function=dict(name="workload"))])
        g.raw = encode(body)
        action = '{"name":"get_order_details","arguments":{"order_id":"test"}}'
        data = b"".join(b"data: " + encode(c) + b"\n\n" for c in fixed(body, action, False))
        g.response.read1.side_effect = [data + b"data: [DONE]\n\n", b""]
        row = g.send()
        self.assertTrue(row["ok"])
        self.assertNotIn("delivered_calls", row)
        self.assertEqual(json.loads(row["calls"][0]["arguments"])["action"], action)


class NativeDialogueTest(unittest.TestCase):
    def test_offline_customer_and_domain_tool_round_trip(self):
        """Exercise the native text orchestrator when its local fixtures are available."""
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from agent_runtime_toolkits.edge.gateway import encode, fixed
        from agent_runtime_toolkits.remote.scenes import Worker
        from agent_runtime_toolkits.remote.server import Session, agent_trace
        from agent_runtime_toolkits.workloads.tau2 import catalog

        source = Path(__file__).resolve().parents[2] / "workloads/tau2-bench"
        if not (source / ".venv/bin/python").exists() or not (source / "data/tau2/domains/retail/tasks.json").exists():
            self.skipTest("Local tau2 retail fixture unavailable")
        scene = next(catalog(source, "three_domain_test", {}, ["retail/5"]))
        ctx = dict(scene=scene, model="demo", model_mode="fixed_sse", seed=42,
                   run_id="offline", trial=1, harness="pi", lease_seconds=45)
        g = gateway()
        g.run.host.provider = (None, None)
        g.run.w = "tau2-bench"
        body = dict(model="demo", stream=True, messages=[], tools=[dict(function=dict(name="workload"))])
        session = Session.__new__(Session)
        session.run, session.id, session.tools, session.seen = g.run, "offline", [], {}
        with TemporaryDirectory() as tmp:
            worker = session.worker = Worker("tau2-bench", Path(tmp), source, ctx, None, {})
            try:
                lookup = json.dumps(dict(name="find_user_id_by_name_zip",
                                         arguments=dict(first_name="Mei", last_name="Kovacs", zip="28236")))
                for index, action in enumerate([None, lookup, None]):
                    g.raw = encode(body)
                    frames = fixed(body, action, action is None)
                    data = b"".join(b"data: " + encode(c) + b"\n\n" for c in frames)
                    g.response.read1.side_effect = [data + b"data: [DONE]\n\n", b""]
                    row = g.send()
                    call, = row.get("delivered_calls", row["calls"])
                    result = session.call(json.loads(call["arguments"]), index)
                    self.assertTrue(result["ok"])
                    self.assertEqual(result["done"], index == 2)
                    self.assertEqual(result["observation"]["role"], ["user", "tool", "user"][index])
                    body["messages"].append(dict(role="tool", content=json.dumps(result)))
                self.assertEqual(g.run.termination_reason, "user_stop")
                g.raw = encode(body)
                g.send()
                self.assertEqual(g.conn.request.call_count, 3)
                result = worker.exchange(op="finalize", trace=agent_trace(g.run.requests))
                self.assertEqual(result["data"]["simulation"]["termination_reason"], "user_stop")
                self.assertEqual(len(result["history"]), 3)
            finally:
                worker.close()


class FailureEvidenceTests(unittest.TestCase):
    def test_only_proven_pre_prompt_exit_exempts_empty_trace(self):
        from agent_runtime_toolkits.remote.evidence import assess, failure_details

        plan = dict(model_trace=dict(route="gateway"))
        edge = dict(meter=dict(exit_code=1), native_failure="missing_workload")
        result = assess(plan, edge, [], [], [], [])
        self.assertEqual(result["execution_status"], "failed")
        self.assertNotIn("trace", result["collection_issues"])
        self.assertIn("scope", result["collection_issues"])
        self.assertEqual(failure_details(edge, [], [], "execution"), ("mcp", "missing_workload"))
        for code in ("agent_run", None):
            edge["native_failure"] = code
            self.assertIn("trace", assess(plan, edge, [], [], [], [])["collection_issues"])

    def test_upstream_error_and_driver_timeout(self):
        from agent_runtime_toolkits.remote.evidence import failure_details

        edge = dict(meter=dict(driver_status=124 << 8), native_failure="idle_timeout")
        request = dict(ok=False, status=400, diagnostic="missing reasoning_content")
        self.assertEqual(failure_details(edge, [request], [], "execution"), ("model", "missing_reasoning_content"))
        self.assertEqual(failure_details(edge, [], [], "execution"), ("driver", "idle_timeout"))

    def test_raw_error_is_never_uploaded_as_native_code(self):
        from agent_runtime_toolkits.remote.client import failure_code
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "failure.code"
            path.write_text("missing_workload")
            self.assertEqual(failure_code(path.parent), "missing_workload")
            path.write_text("missing_workload: secret")
            self.assertIsNone(failure_code(path.parent))
