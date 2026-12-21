import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.remote.client import batch_label
from agent_runtime_toolkits.remote.evidence import chain, decode_detail
from agent_runtime_toolkits.remote.plan import plan, provider, selected, settings, validate_url
from agent_runtime_toolkits.remote.server import Session
from agent_runtime_toolkits.remote.stream import Events
from agent_runtime_toolkits.remote.timeline import align, windows


class RemotePlan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        key = root / "key"
        key.write_text("x" * 48)
        config = root / "config.toml"
        config.write_text(Path("configs/remote.toml").read_text().replace(".runtime/remote-v6.key", str(key)))
        self.args = SimpleNamespace(model=None, live=False, config=config)

    def test_batch_label(self):
        self.assertRegex(batch_label(None, False), r"^[0-9]{8}-[0-9]{6}$")
        for resume in (False, True):
            self.assertEqual(batch_label(Path("pi-01"), resume), "pi-01")
        with self.assertRaisesRegex(ConfigError, "--output"):
            batch_label(None, True)

    def test_complete_unique_and_secret_free(self):
        cfg = settings(self.args, server=True)
        doc = plan(cfg["base"], {})
        self.assertEqual(len(set(map(tuple, doc["cases"].values()))), 72)
        self.assertNotIn(cfg["control_key"], json.dumps(doc))
        self.assertEqual(provider(cfg, Path("/does-not-exist")), (None, None))

    def test_subset_and_duplicates(self):
        base = settings(self.args, server=True)["base"]
        base["tasks"]["simuhome"] = [2]
        doc = plan(base, dict(harness=["pi", "dsh"], workload=["simuhome", "tau2-bench"]))
        self.assertEqual(doc["count"], 8)
        for invalid in ([], [3, 3], [True], [1.0], ["all", 1], [4]):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                selected(invalid, (1, 2, 3))

    def test_live_requires_two_switches(self):
        self.args.model = "real"
        with self.assertRaises(ConfigError):
            settings(self.args, server=True)
        self.args.live = True
        cfg = settings(self.args, server=True)
        with patch.dict(
            os.environ,
            dict(
                MODEL_API_KEY_ENV="TEST_KEY",
                TEST_KEY="mock-secret",
                MODEL_NAME="mock-model",
                MODEL_PROTOCOL="openai",
            ),
            clear=True,
        ):
            model, key = provider(cfg, None)
            self.assertEqual((model.name, key), ("mock-model", "mock-secret"))
        self.args.model = "fixture"
        with self.assertRaises(ConfigError):
            settings(self.args, server=True)

    def test_no_local_fallback(self):
        for value in (
            "http://127.0.0.1",
            "http://[::1]",
            "http://[::ffff:127.0.0.1]",
            "http://0.0.0.0",
            "http://user:pass@example.org",
            "http://example.org?token=1",
        ):
            with self.assertRaises(ConfigError):
                validate_url(value, dict(deployment="vm_host", allow_http=True), False)


class Observation(unittest.TestCase):
    def test_no_first_content_from_role_ping_or_usage(self):
        row = {"events": 0}
        stream = Events(row)
        stream.feed(b': ping\r\n\r\ndata: {"choices":[{"delta":{"role":"assistant"}}]}\r\n\r\n', 1, 2)
        stream.feed(b'data: {"usage":{"prompt_tokens":3}}\n\n', 2, 3)
        self.assertNotIn("first_content_ns", row)
        stream.feed(b'data: {"choices":[{"delta":{"tool_calls":[{"function":{"name":"get', 3, 4)
        stream.feed(b'_rooms"}}]}}]}\n\ndata: [DONE]\n\n', 4, 5)
        self.assertEqual(row["first_tool_ns"], 4)
        self.assertEqual(row["first_content_written_ns"], 5)
        self.assertTrue(row["done"])

    def test_session_deduplicates_and_enforces_action(self):
        session = Session.__new__(Session)
        session.action, session.id = "look", "abc"
        session.worker = Mock()
        session.worker.call.return_value = dict(ok=True)
        session.seen, session.tools = {}, []
        one = session.call({"action": "look"}, "x")
        self.assertEqual(session.call({"action": "look"}, "x"), one)
        with self.assertRaises(ValueError):
            session.call({"action": "edit"}, "x")
        session.worker.call.assert_called_once_with("look")

    def test_ambiguous_matching_does_not_guess(self):
        tools = [dict(receipt="r", action="look", start_ns=5, end_ns=7, native_id=None)]
        calls = [dict(name="workload", id=x, arguments='{"action":"look"}') for x in ("a", "b")]
        requests = [
            dict(request_id="1", calls=calls, start_ns=2, ok=True, feedback=[]),
            dict(request_id="2", calls=[], start_ns=9, ok=True, feedback=["r"]),
        ]
        chain(requests, tools)
        self.assertNotIn("tool_call_id", tools[0])
        self.assertEqual(tools[0]["feedback_request"], "2")
        tools[0]["native_id"] = "b"
        chain(requests, tools)
        self.assertEqual(tools[0]["tool_call_id"], "b")

    def test_segments_without_filling_gap(self):
        points = [dict(t_mono_ns=i * 10**8, cpu_us=i * 100000, memory_bytes=4) for i in (0, 2, 9, 11)]
        events = align(
            "oh-my-pi",
            dict(
                events=[{"mono_ns": 135, "utc_ms": 2100}],
                node={"utc_ns": 10**9, "mono_ns": 0, "sync_error_ns": None},
            ),
            points,
        )
        self.assertEqual(events[0]["edge_ns"], 1100000000)
        a, b = windows(points, 200, events)
        self.assertEqual((a["covered_ns"], b["covered_ns"]), (300000000, 100000000))
        self.assertEqual(b["mean_cores"], 1)

    def test_unstable_process_is_not_full_memory(self):
        raw = b"#1\nP42 20\n@smaps_rollup -1\nE21 300\n!500 1\n"
        (data,) = decode_detail(raw)
        self.assertFalse(data["processes"][0]["stable"])
        self.assertNotIn("pss_bytes", data["processes"][0])


class Proxy(unittest.TestCase):
    def setUp(self):
        import io
        from email.message import Message

        self.headers = Message()
        self.headers["Content-Type"] = "text/event-stream"
        self.handler = SimpleNamespace(
            started=1,
            wfile=io.BytesIO(),
            send_header=Mock(),
            send_response=Mock(),
            end_headers=Mock(),
            reply=Mock(),
        )
        self.conn = Mock()
        self.conn.sock = None
        self.response = self.conn.getresponse.return_value
        self.response.headers = self.headers
        self.response.status = 200
        self.run = SimpleNamespace(
            id="one",
            model="cap-model",
            tool="cap-tool",
            fixture="cap-fixture",
            connection=self.conn,
            plan={"model": "demo", "model_trace": {"gateway_capture": True}},
            host=SimpleNamespace(
                provider=(None, None),
                paused=False,
                any_success=False,
                key="cap-control",
                local=lambda _: "http://127.0.0.1:3333",
            ),
            requests=[],
            tools=[],
        )
        self.raw = b'{ "model": "demo", "messages": [], "stream": true, "tools": [{"name":"untouched"}] }'
        self.first = b':ping\n\ndata: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        self.last = b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

    def send(self):
        from agent_runtime_toolkits.remote.stream import relay

        relay(self.handler, self.run, self.raw, json.loads(self.raw))
        return self.run.requests[-1]

    def test_forward_before_completion_and_preserve_bytes(self):
        def chunks():
            yield self.first[:19]
            self.assertIn(self.first[:19], self.handler.wfile.getvalue())
            yield self.first[19:] + self.last
            yield b""

        self.response.read1.side_effect = chunks()
        row = self.send()
        self.assertTrue(row["ok"])
        self.assertEqual(self.conn.request.call_args.args[2], self.raw)
        self.assertEqual(row["text"], "hi")
        self.assertEqual(row["response_bytes"], len(self.first + self.last))
        self.assertEqual(row["usage_source"], "missing")

    def test_503_only_sdk_retries(self):
        self.response.status = 503
        self.response.read1.side_effect = [b"unavailable", b""]
        self.assertFalse(self.send()["ok"])
        self.handler.send_response.assert_called_once_with(503)
        self.conn.request.assert_called_once()
        self.response.status = 200
        self.response.read1.side_effect = [self.first + self.last, b""]
        row = self.send()
        self.assertEqual((row["turn_id"], row["attempt"]), (1, 2))

    def test_truncated_and_peer_cancel(self):
        self.response.read1.side_effect = [self.first, b""]
        row = self.send()
        self.assertFalse(row["ok"])
        self.assertEqual(row["text"], "hi")
        self.response.read1.side_effect = [self.first, b""]
        self.handler.wfile = Mock()
        self.handler.wfile.write.side_effect = BrokenPipeError
        row = self.send()
        self.conn.close.assert_called_once()
        self.assertEqual(row["response_bytes"], 0)
        self.assertFalse(row["ok"])

    def test_telemetry_saturation_does_not_block_stream(self):
        import queue

        self.response.read1.side_effect = [self.first, self.last, b""]
        with patch.object(queue.Queue, "put_nowait", side_effect=queue.Full):
            row = self.send()
        self.assertEqual(row["dropped_bytes"], len(self.first + self.last))
        self.assertIn(self.last, self.handler.wfile.getvalue())
        self.assertFalse(row["ok"])


class Controls(unittest.TestCase):
    def test_no_live_calibration(self):
        from agent_runtime_toolkits.remote.calibration import configure

        with self.assertRaises(ConfigError):
            configure({"mode": "live"}, "S0")

    def test_reject_positive_overhead_even_when_task_is_faster(self):
        from agent_runtime_toolkits.remote.calibration import compare

        off = dict(
            case="one",
            archive_ok=True,
            verified=True,
            task_checked=True,
            tools=1,
            cpu_us=1000,
            kernel_peak_bytes=10000,
            harness_wall_ns=1000,
        )
        on = dict(off, cpu_us=995, observer_cpu_us=61, observer_peak_bytes=200, harness_wall_ns=800)
        result = compare(off, on)
        self.assertEqual(result["status"], "exceeded")
        self.assertAlmostEqual(result["percent"]["combined_cpu_us"], 5.6)

    def test_no_zero_denominator_pass(self):
        from agent_runtime_toolkits.remote.calibration import compare_idle

        sample = {"cpu_us": 0, "memory_bytes": 0, "sampled_peak_bytes": 0}
        row = {"harness": sample, "observer": sample}
        self.assertEqual(compare_idle(row, row)["status"], "unverified")


@unittest.skipUnless(os.getenv("ART_REMOTE_HTTP_TEST"), "Requires loopback TCP")
class RemoteIntegration(unittest.TestCase):
    """Exercise independent listeners and a real HTTP client with a tiny in-memory scene."""

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        from agent_runtime_toolkits.remote import server
        from agent_runtime_toolkits.remote.plan import request

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = "a" * 64
        (self.root / "key").write_text(self.key)
        config = self.root / "config.toml"
        text = (
            Path("configs/remote.toml").read_text().replace(".runtime/remote-v6.key", str(self.root / "key"))
        )
        text = text.replace("vm_host", "local_http").replace('workloads = "all"', 'workloads = ["simuhome"]')
        text = text.replace("server_metrics = true", "server_metrics = false")
        text = text.replace("runs/remote-v6", str(self.root))
        ports = {}
        servers = {}
        for name, port in (("control", 18400), ("simuhome", 18101), ("model", 18500), ("fixture", 18501)):
            listener = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            self.addCleanup(listener.server_close)
            ports[name] = listener.server_port
            servers[name] = listener
            text = text.replace(f"192.168.136.1:{port}", f"127.0.0.1:{listener.server_port}")
        config.write_text(text)
        args = SimpleNamespace(model=None, live=False, env_file=None, config=config)
        self.enterContext(patch.object(server, "freeze", return_value={"simuhome/1": {"task": "a"}}))
        worker = self.enterContext(patch.object(server, "Worker")).return_value
        worker.action = "look"
        worker.call.return_value = dict(ok=True, start_ns=1, end_ns=2, observation="fixture")
        host = server.Host(args)
        host.ports = ports
        for name, listener in servers.items():
            listener.host, listener.role = host, name
            listener.session_lock, listener.session = threading.Lock(), None
            threading.Thread(target=listener.serve_forever, args=(0.01,), daemon=True).start()
            self.addCleanup(listener.shutdown)
        self.host = host
        self.worker = worker
        self.control = lambda route, method="POST", body=None, headers=None: request(
            host.local("control") + route, method, body, self.key, headers
        )
        self.body = dict(base=host.cfg["base"], harness=["pi"], task=[1], label="sample", preview=False)

    def test_auth_preview_and_idempotent_upload(self):
        from agent_runtime_toolkits.remote.plan import request, digest
        from agent_runtime_toolkits.remote.evidence import report
        from agent_runtime_toolkits.edge.gateway import encode

        with self.assertRaises(ConfigError):
            request(self.host.local("control") + "/v1/batches", "POST", self.body)
        with self.assertRaises(ConfigError):
            request(self.host.local("simuhome") + "/v1/sessions", "POST", {}, self.key)
        preview = self.control("/v1/batches", body=dict(self.body, preview=True))
        self.assertEqual(preview["count"], 1)
        self.assertFalse((self.root / "sample").exists())
        with self.assertRaises(ConfigError):
            self.control("/v1/batches", body=dict(self.body, label="../unsafe"))
        batch = self.control("/v1/batches", body=self.body)
        route = "/v1/batches/" + batch["batch_id"] + "/next"
        item = self.control(route)
        with self.assertRaises(ConfigError):
            self.control(route)
        url = item["cfg"]["tool_url"] + "/v1/tools/call"
        one = request(url, "POST", dict(action="look", id="one"))
        self.assertEqual(one, request(url, "POST", dict(action="look", id="one")))
        self.worker.call.assert_called_once()
        with self.assertRaises(ConfigError):
            request(item["cfg"]["url"] + "/v1/tools/call", "POST", dict(action="look"))
        uid = item["run_id"]
        path = f"/v1/runs/{uid}/evidence"
        evidence = encode(dict(run_id=uid, error="test"))
        with self.assertRaises(ConfigError):
            self.control(path, "PUT", evidence)
        headers = {"X-Content-SHA256": digest(evidence)}
        row = self.control(path, "PUT", evidence, headers)
        self.assertEqual(row, self.control(path, "PUT", evidence, headers))
        self.assertTrue(self.control(route)["complete"])
        self.worker.close.assert_called_once()
        with self.assertRaises(ConfigError):
            request(url, "POST", dict(action="look"))
        folder = self.root / "sample"
        opts = SimpleNamespace(require_all=False, require_grid=False, require_cgroup=False)
        self.assertEqual(report(folder, opts)["verified_archives"], 1)
        (folder / row["reference"] / "tools.jsonl").unlink()
        self.assertEqual(report(folder, opts)["statuses"], {"archive": 1})
        (folder / "batch.jsonl").write_bytes(b"")
        self.assertEqual(report(folder, opts)["not_started"], [item["case"]])
