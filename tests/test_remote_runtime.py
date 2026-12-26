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
    def test_long_idle_reconnects_before_post_without_a_retry(self, sleep):
        for gap, reuse in ((59_999_999_999, True), (60_000_000_000, False)):
            with self.subTest(gap=gap):
                g = gateway()
                g.response.read1.side_effect = [g.first + g.last, b""] * 2
                first = g.send()
                g.conn.sock = object()
                g.conn.close.side_effect = lambda: setattr(g.conn, "sock", None)
                g.handler.started = first["end_ns"] + gap
                second = g.send()
                self.assertTrue(second["ok"])
                self.assertEqual(second["reused"], reuse)
                self.assertEqual((second["turn_id"], second["attempt"]), (2, 1))
                self.assertEqual(g.conn.request.call_count, 2)
                self.assertEqual(g.conn.close.call_count, int(not reuse))
                sleep.assert_not_called()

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

    def test_first_rejected_tool_turn_does_not_pause_other_cases(self, sleep):
        for diagnostic, paused in ((b"missing tool_call_id", False), (b"context_length_exceeded", False),
                                   (b"unknown model", True)):
            with self.subTest(diagnostic=diagnostic):
                g = gateway()
                g.response.status = 400
                g.response.read1.side_effect = [diagnostic, b""]
                self.assertFalse(g.send()["ok"])
                self.assertEqual(g.run.host.paused, paused)
                g.conn.request.assert_called_once()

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


class RouteFeedbackTests(unittest.TestCase):
    def test_tool_config_echo_is_masked_before_forwarding_and_capture(self):
        g = gateway()
        messages = [
            {"role": "tool", "tool_call_id": "a", "content": "http://edge/cap-model/v1"},
            {"role": "tool", "tool_call_id": "b", "content": [{"type": "text", "text": "/cap-tool/mcp"}]},
        ]
        g.raw = json.dumps(dict(json.loads(g.raw), messages=messages)).encode("utf-8")
        g.response.read1.side_effect = [g.first + g.last, b""]
        row = g.send()
        sent = g.conn.request.call_args.args[2]
        self.assertTrue(row["ok"] and row["tool_route_redacted"])
        self.assertEqual(row["received_bytes"], len(g.raw))
        self.assertEqual(row["request_bytes"], len(sent))
        self.assertEqual(json.loads(sent), row["input"])
        self.assertEqual(sent.count(b"[redacted]"), 2)
        self.assertNotIn(b"cap-", sent)

    def test_other_capabilities_and_non_tool_messages_still_fail_closed(self):
        for role, token in (("user", "cap-model"), ("tool", "cap-control"), ("tool", "cap-fixture")):
            g = gateway()
            g.raw = json.dumps(dict(json.loads(g.raw), messages=[dict(role=role, content=token)])).encode("utf-8")
            with self.assertRaisesRegex(ValueError, "Capability"):
                g.send()
            g.conn.request.assert_not_called()
            self.assertFalse(g.run.requests)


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
            risk = data["risk_profiles"]["edge"]
            self.assertNotIn("allowed_tools", risk)
            self.assertEqual(risk["level"], "full")
            self.assertEqual(risk["allowed_commands"], ["*"])
            self.assertFalse(risk["block_high_risk_commands"])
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
                pico(root, root, dict(cfg, provider_protocol="deepseek", model="deepseek-flash",
                                      tool_url="http://localhost"), {})
            data = json.loads((root / ".picoclaw/config.json").read_text())
            self.assertEqual(data["agents"]["defaults"]["provider"], "deepseek")
            self.assertEqual(set(data["tools"]), {"mcp"})
            self.assertNotIn("max_inline_text_chars", data["tools"]["mcp"])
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
                              id="run", session_url="local", n="telecom/example", tool="tool", model="model")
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


class SoloGatewayTests(unittest.TestCase):
    def test_text_and_finish_are_not_converted_to_user_turns(self):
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
                self.assertEqual(agent_trace([row])["answer"], "Done")
                self.assertNotIn("delivered_calls", row)
                wire = g.handler.wfile.getvalue()
                delivered = Events({"events": 0})
                while wire:
                    size, wire = wire.split(b"\r\n", 1)
                    length = int(size, 16)
                    delivered.feed(wire[:length], 1, 2)
                    wire = wire[length+2:]
                self.assertEqual(delivered.row["finish_reason"], row["finish_reason"])
                self.assertTrue(delivered.row["done"])
                self.assertEqual(list(delivered.calls.values()), row["calls"])

    def test_explicit_domain_action_not_rewritten(self):
        from agent_runtime_toolkits.edge.gateway import encode, fixed
        g = gateway()
        g.run.w = "tau2-bench"
        body = dict(model="demo", stream=True, messages=[], tools=[dict(function=dict(name="workload"))])
        g.raw = encode(body)
        action = '{"name":"check_network_status"}'
        data = b"".join(b"data: " + encode(c) + b"\n\n" for c in fixed(body, action, False))
        g.response.read1.side_effect = [data + b"data: [DONE]\n\n", b""]
        row = g.send()
        self.assertTrue(row["ok"])
        self.assertNotIn("delivered_calls", row)
        self.assertEqual(json.loads(row["calls"][0]["arguments"])["action"], action)


class NativeSoloTest(unittest.TestCase):
    def test_native_solo_replay_and_aggregate(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from agent_runtime_toolkits.remote.scenes import Worker, offline
        from agent_runtime_toolkits.workloads import tau2

        source = Path(__file__).resolve().parents[2] / "workloads/tau2-bench"
        if not (source / ".venv/bin/python").exists() or not (source / tau2.DATA / "tasks.json").exists():
            self.skipTest("Local Telecom fixture unavailable")
        scenes = {s["task"]: s for s in tau2.catalog(source, tau2.SETS[0], {})}
        self.assertEqual(len(scenes), 114)
        self.assertEqual(sum("ACTION" in s["reward_basis"] for s in scenes.values()), 20)
        members = []
        for uid, actions in [
            ("telecom/[mobile_data_issue]airplane_mode_on|user_abroad_roaming_enabled_off[PERSONA:None]", [("toggle_airplane_mode", {}), ("toggle_roaming", {})]),
            ("telecom/[service_issue]airplane_mode_on|lock_sim_card_pin[PERSONA:Easy]",
             [("transfer_to_human_agents", {"summary": "SIM locked"})]),
        ]:
            ctx = dict(scene=scenes[uid], model="demo", model_mode="fixed_sse", seed=42,
                       run_id=str(len(members)), trial=1, harness="pi")
            with TemporaryDirectory() as tmp:
                worker = Worker("tau2-bench", Path(tmp), source, ctx, None)
                try:
                    self.assertIn("check_network_status", worker.spec["description"])
                    self.assertFalse(worker.exchange(op="step", action='{"name":"respond"}')["ok"])
                    for name, args in actions + [("done", {})]:
                        result = worker.exchange(op="step", action=json.dumps(dict(name=name, arguments=args)))
                        self.assertTrue(result["ok"])
                        self.assertEqual(result["done"], name == "done")
                    self.assertEqual(result["termination_reason"], "agent_stop")
                    data = worker.exchange(op="finalize", trace={})["data"]
                    self.assertIn(data["task"]["ticket"], worker.spec["prompt"])
                    self.assertFalse(data["judge"])
                    self.assertNotRegex(json.dumps(data), "sha256|git_commit|digest")
                finally:
                    worker.close()
            result = offline(source, "tau2-bench", dict(op="evaluate", data=data, options={}), {})
            metrics = result["native_metrics"]
            self.assertEqual(metrics["reward"], 1)
            self.assertEqual(set(metrics["reward_breakdown"]), set(scenes[uid]["reward_basis"]))
            self.assertNotIn("db_check", metrics)
            members.append(dict(input=data, metrics=metrics))
        # Dropping the transfer must fail ACTION even if every state assertion still holds.
        from copy import deepcopy
        incomplete = deepcopy(members[-1]["input"])
        incomplete["simulation"]["messages"] = incomplete["simulation"]["messages"][-1:]
        failed = offline(source, "tau2-bench", dict(op="evaluate", data=incomplete, options={}), {})
        self.assertEqual(failed["native_metrics"]["reward_breakdown"]["ACTION"], 0)
        self.assertEqual(failed["native_metrics"]["reward"], 0)
        report = offline(source, "tau2-bench", dict(op="aggregate", members=members), {})
        self.assertEqual(report["native_metrics"]["db_not_checked"], 2)
        self.assertEqual(report["native_metrics"]["avg_reward"], 1)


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
