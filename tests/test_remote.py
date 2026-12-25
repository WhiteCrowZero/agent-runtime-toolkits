import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.remote.client import batch_label
from agent_runtime_toolkits.remote.display import progress_line
from agent_runtime_toolkits.remote.evidence import chain, decode_detail
from agent_runtime_toolkits.remote.frame_bridge import FrameHandler
from agent_runtime_toolkits.remote.plan import plan, provider, selected, settings, validate_url
from agent_runtime_toolkits.remote.server import Session
from agent_runtime_toolkits.remote.stream import Events
from agent_runtime_toolkits.remote.timeline import windows


def synthetic_catalog(base, tasks=("A/01", "A/02", "A/03")):
    catalogs = {
        w: dict(
            ids=list(tasks),
            blocked=[],
            requires=[],
            source="/tmp",
            entry="test",
            task_set=base["task_sets"][w],
        )
        for w in base["workloads"]
    }
    scenes = {
        w + "/" + task: dict(
            task=task, split="test", missing=[], online=False, judge=False
        )
        for w in catalogs
        for task in tasks
    }
    return dict(base, catalogs=catalogs, scenes=scenes)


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

    def test_archive_sync_failure_does_not_publish_manifest(self):
        from agent_runtime_toolkits.remote.storage import commit_manifest

        root = self.args.config.parent / "case" / "attempt"
        root.mkdir(parents=True)
        (root / "result.json").write_bytes(b"{}")
        with patch("os.fsync", side_effect=OSError("sync failed")), self.assertRaises(OSError):
            commit_manifest(root, ["result.json"], b"{}")
        self.assertFalse((root / "manifest.json").exists())

    @patch("agent_runtime_toolkits.remote.server.freeze",
           side_effect=lambda root, base, workloads, env: synthetic_catalog(base))
    def test_live_batches_restart(self, freeze):
        from agent_runtime_toolkits.remote.server import Host, Run

        self.args.model, self.args.live = "real", True
        self.args.env_file = self.args.config.parent / ".env"
        self.args.env_file.write_text("MODEL_API_KEY_ENV=TEST_KEY\nTEST_KEY=mock-secret\n"
                                       "MODEL_NAME=mock-model\nMODEL_PROTOCOL=openai\n")

        def restart():
            with patch.dict(os.environ, {}, clear=True):
                host = Host(self.args)
            host.server["output_root"] = str(self.args.config.parent)
            host.base["collection"]["server_metrics"] = False
            return host

        def next_item(host):
            handler = SimpleNamespace(command="POST", path=f"/v1/batches/{host.batch}/next")
            with patch.object(Run, "open", lambda run: dict(case=run.case)):
                return host.control(handler, b"")

        def finish(host, error=None):
            run = host.run
            run.requests = [dict(session_id=run.id, turn_id=1, request_id="one", end_ns=1, start_ns=0,
                                 ok=True, estimated_usd=0, dropped_bytes=0, request_bytes=1, response_bytes=1)]
            with patch.object(Run, "close"):
                host.finish(dict(meter=dict(exit_code=0), error=error))

        host = restart()
        body = dict(base=host.cfg["base"], harness=["pi"], workload=["simuhome"],
                    preview=False, label="batch", limit=1)
        for invalid in (dict(limit=0), dict(resume=True), dict(retry_failed=True)):
            with self.assertRaises(ConfigError):
                host.start(dict(body, **invalid), continuation=True)
        first = host.start(body, continuation=True)
        self.assertEqual(first["scheduled"], 1)
        self.assertTrue(next_item(host)["case"].startswith("000001"))
        finish(host)
        self.assertEqual(next_item(host)["pending"], 2)
        # A damaged paid result must neither be replayed nor block the untouched cases.
        manifest = host.path / host.history[0]["reference"] / "manifest.json"
        original = manifest.read_bytes()
        manifest.write_bytes(b"")
        partial = restart()
        self.assertEqual(partial.start(body, continuation=True)["failed"], 1)
        self.assertTrue(next_item(partial)["case"].startswith("000002"))
        manifest.write_bytes(original)
        # Simulate a crash between sealing the first archive and appending its index.
        (host.path / "batch.jsonl").write_bytes(b'{"case":')
        host = restart()
        second = host.start(dict(body, limit=2), continuation=True)
        self.assertEqual(second["batch_id"], first["batch_id"])
        self.assertNotEqual(second["session_id"], first["session_id"])
        self.assertEqual(second["completed"], 1)
        self.assertTrue(next_item(host)["case"].startswith("000002"))
        finish(host, "interrupted")
        self.assertIsNone(host.batch)
        host = restart()
        with self.assertRaises(ConfigError):
            host.start(dict(body, timeout_s=42), continuation=True)
        host.start(dict(body, limit=2), continuation=True)
        self.assertTrue(next_item(host)["case"].startswith("000002"))
        finish(host, "model")
        self.assertTrue(next_item(host)["case"].startswith("000003"))
        finish(host)
        self.assertEqual(next_item(host)["failed"], 1)
        host = restart()
        self.assertEqual(host.start(body, continuation=True)["scheduled"], 0)
        self.assertTrue(next_item(host)["complete"])
        host.start(dict(body, retry_failed=True), continuation=True)
        self.assertTrue(next_item(host)["case"].startswith("000002"))
        finish(host)
        self.assertEqual(next_item(host)["completed"], 3)
        from agent_runtime_toolkits.remote.evaluation import evaluate

        args = SimpleNamespace(batch=host.path, scores_root=None, run_id=None, aggregate=False, plan_only=True)
        with patch("agent_runtime_toolkits.remote.evaluation.evaluate_one", return_value=dict(status="pending")):
            runs = evaluate(args)["runs"]
            self.assertEqual({r["run_id"] for r in runs}, {r["run_id"] for r in host.rows.values()})
            args.run_id = [host.history[1]["run_id"]]
            self.assertEqual([r["run_id"] for r in evaluate(args)["runs"]], args.run_id)

        # With a completely lost index, recover interrupted, failed and paid
        # successful attempts in publication order, independent of UUID order.
        (host.path / "batch.jsonl").write_bytes(b"")
        self.assertEqual(restart().start(body, continuation=True)["scheduled"], 0)
        # A zero-byte manifest must not trigger an implicit paid replay.
        row = host.history[-1]
        (host.path / row["reference"] / "manifest.json").write_bytes(b"")
        damaged = restart()
        summary = damaged.start(body, continuation=True)
        self.assertEqual(summary["invalid_archives"], [row["case"]])
        self.assertEqual((summary["scheduled"], summary["failed"]), (0, 1))
        self.assertFalse(next_item(damaged)["ok"])
        self.assertEqual(damaged.rows[row["case"]]["failure_reason"], "missing/empty manifest.json")
        self.assertEqual(restart().start(dict(body, retry_failed=True), continuation=True)["scheduled"], 1)
        (host.path / "batch.jsonl").write_bytes(b"")
        (host.path / row["reference"] / "result.json").write_bytes(b"")
        blocked = restart().start(body, continuation=True)
        self.assertEqual((blocked["scheduled"], blocked["invalid_archives"]), (0, [row["case"]]))
        self.assertEqual(restart().start(dict(body, retry_failed=True), continuation=True)["scheduled"], 1)

    def test_complete_unique_and_secret_free(self):
        cfg = settings(self.args, server=True)
        doc = plan(synthetic_catalog(cfg["base"], ["A/001", "中文"]), {})
        self.assertEqual(cfg["base"]["workloads"], ["simuhome", "tau2-bench", "alfworld-visual"])
        self.assertEqual(cfg["base"]["task_sets"]["tau2-bench"], "telecom_solo_base")
        self.assertEqual(doc["local_tools"], "native")
        self.assertEqual(len(set(map(tuple, doc["cases"].values()))), 36)
        self.assertNotIn(cfg["control_key"], json.dumps(doc))
        self.assertEqual(provider(cfg, Path("/does-not-exist")), (None, None))

    def test_eval_profile_rejects_old_oracle_overrides(self):
        cfg = settings(self.args, server=True)
        observation = cfg["base"]["alfworld_observation"]
        self.assertEqual(observation["config"], "configs/eval_config.yaml")
        self.assertFalse(observation["load_receps"])
        self.args.config.write_text(self.args.config.read_text().replace(
            '[workloads.alfworld-visual]', '[workloads.alfworld-visual]\ncarrying_horizon = 45'))
        with self.assertRaisesRegex(ConfigError, "carrying_horizon"):
            settings(self.args, server=True)

    def test_document_search_is_explicit_live_only_and_secret_free(self):
        from agent_runtime_toolkits.remote.scenes import freeze

        self.args.config.write_text(self.args.config.read_text().replace(
            '[workloads.simuhome]', '[workloads.simuhome]\ncluster_doc = true'))
        self.assertNotIn("simuhome_cluster_doc", settings(self.args, server=True)["base"])
        self.args.model, self.args.live = "real", True
        base = settings(self.args, server=True)["base"]
        root = self.args.config.parent
        index = root / "simuhome/data/vector_db/matter_index"
        index.mkdir(parents=True)
        for name in ("index.pkl", "index.faiss"):
            (index / name).touch()
        with patch("agent_runtime_toolkits.workloads.simuhome.catalog", return_value=[{"task": "a"}]), \
             patch.dict(os.environ, {"SIMUHOME_EMBEDDINGS_API_KEY": ""}):
            blocked = freeze(root, base, ["simuhome"], {})["catalogs"]["simuhome"]["blocked"]
            self.assertTrue(any("SIMUHOME_EMBEDDINGS_API_KEY" in reason for reason in blocked))
            os.environ["SIMUHOME_EMBEDDINGS_API_KEY"] = "secret-for-embeddings"
            frozen = freeze(root, base, ["simuhome"], {})
            self.assertTrue(frozen["scenes"]["simuhome/a"]["cluster_doc"])
            self.assertNotIn("secret-for-embeddings", json.dumps(frozen))

    def test_seeded_dispatch(self):
        base = synthetic_catalog(settings(self.args, server=True)["base"])
        one = plan(dict(base, seed=42, trials=2), {})
        two = plan(dict(base, seed=43, trials=2), {})
        self.assertEqual(one, plan(dict(base, seed=42, trials=2), {}))
        self.assertNotEqual(list(one["cases"].values()), list(two["cases"].values()))
        self.assertCountEqual(one["cases"].values(), two["cases"].values())
        for i, (case, (h, w, _)) in enumerate(one["cases"].items(), 1):
            self.assertEqual(case, f"{i:06}-{h}-{w}-{one['trials_by_case'][case]['trial']}")

    def test_subset_and_duplicates(self):
        base = settings(self.args, server=True)["base"]
        base = synthetic_catalog(base)
        base["tasks"]["simuhome"] = ["A/02"]
        doc = plan(base, dict(harness=["pi", "dsh"], workload=["simuhome", "tau2-bench"]))
        self.assertEqual(doc["count"], 8)
        self.assertEqual(doc["dsh"], dict(profile="sdk-minimal", reasoning_effort="high", thinking_format="openai"))
        self.assertNotIn("dsh", plan(base, dict(harness=["pi"])))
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
        session.run = Mock()
        session.action, session.id = "look", "abc"
        session.worker = Mock()
        session.worker.exchange.return_value = dict(ok=True)
        session.seen, session.tools = {}, []
        one = session.call({"action": "look"}, "x")
        self.assertEqual(session.call({"action": "look"}, "x"), one)
        with self.assertRaises(ValueError):
            session.call({"action": "edit"}, "x")
        session.worker.exchange.assert_called_once_with(op="step", action="look")

    def test_mcp_visual_result_is_structured_and_replayable(self):
        session = Session.__new__(Session)
        session.run = Mock()
        session.worker = Mock()
        image = dict(type="image", mimeType="image/png", data="YWJj")
        session.worker.exchange.return_value = dict(ok=True, observation=dict(image=image, feedback="ok"))
        session.seen, session.tools, session.id = {}, [], "run"
        body = dict(method="tools/call", id=3, params=dict(name="workload", arguments=dict(action="look")))
        reply, status = session.mcp(body)
        self.assertEqual(status, 200)
        text, frame = reply["result"]["content"]
        self.assertEqual(frame, image)
        self.assertNotIn(image["data"], text["text"])
        visible = json.loads(text["text"])
        self.assertEqual(visible["observation"], {"feedback": "ok"})
        self.assertEqual(visible["receipt"], session.tools[0]["receipt"])
        self.assertEqual(session.tools[0]["observation"]["image"], image)
        self.assertEqual(session.mcp(body), (reply, status))
        session.worker.exchange.assert_called_once()

    def test_image_must_follow_feedback(self):
        from agent_runtime_toolkits.remote.evidence import assess

        image = dict(type="image_url", image_url={"url": "data:image/png;base64,YWJj"})
        messages = [dict(role="user", content=[image]), dict(role="tool", content="receipt-1")]
        req = dict(request_id="r", input=dict(messages=messages), ok=True, dropped_bytes=0)
        tool = dict(receipt="receipt-1", tool_call_id="x", feedback_request="r", observation={"image": {}})
        args = (dict(model_trace=dict(route="gateway", gateway_capture=True)), {}, [req], [tool], [], [])
        self.assertIn("visual_feedback", assess(*args)["collection_issues"])
        messages.append(dict(role="user", content=[image]))
        self.assertNotIn("visual_feedback", assess(*args)["collection_issues"])

    def test_edge_ignores_session_logs_and_markers(self):
        from agent_runtime_toolkits.remote.client import collect

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            home = root / "home"
            home.mkdir()
            (root / "meter.json").write_text('{"exit_code":1,"verified":false}')
            (home / "milestones.json").write_text("invalid")
            (home / "session.jsonl").write_text('{"type":"turn"}')
            (root / "agent.log").write_text("agent.llm.tool_call")
            edge = collect(dict(folder=folder, id="run", parent=None, harness="pi", scope={}, node={}, runtime={}, control={}))
            self.assertFalse({"events", "default_events", "log_markers", "error_tail"} & edge.keys())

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

    def test_identical_parallel_actions_follow_receipts_not_order(self):
        calls = [dict(name="workload", id=x, arguments='{"action":"look"}') for x in ("a", "b")]
        tools = [dict(receipt=r, action="look", start_ns=5, end_ns=7, native_id=None)
                 for r in ("receipt2", "receipt1")]
        messages = [dict(role="tool", tool_call_id=x, content=r)
                    for x, r in (("a", "receipt1"), ("b", "receipt2"))]
        chain([dict(request_id="1", calls=calls, start_ns=2, ok=True, feedback=[]),
               dict(request_id="2", start_ns=9, ok=True, feedback=["receipt1", "receipt2"],
                    input=dict(messages=messages))], tools)
        self.assertEqual([t["tool_call_id"] for t in tools], ["b", "a"])

    def test_counter_read_overlapping_close_stays_outside_session(self):
        from agent_runtime_toolkits.remote.timeline import session_window

        edge = dict(lifetime={}, meter=dict(start_ns=10, end_ns=30, samples=2))
        fast = [dict(t_mono_ns=12, read_duration_ns=2), dict(t_mono_ns=29, read_duration_ns=3)]
        inside, _, outside, _ = session_window(edge, fast, [])
        self.assertEqual(inside, fast[:1])
        self.assertEqual(outside, fast[1:])

    def test_segments_without_filling_gap(self):
        points = [dict(t_mono_ns=i * 10**8, cpu_us=i * 100000, memory_bytes=4) for i in (0, 2, 9, 11)]
        a, b = windows(points, 200)
        self.assertNotIn("events", a)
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
            h="pi",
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

    def test_gateway_checks_initial_image_for_every_harness(self):
        from agent_runtime_toolkits.edge.runner import HARNESSES
        from agent_runtime_toolkits.edge.native import dsh_settings

        self.run.initial_image = {"data": "YWJj"}
        self.run.plan["dsh"] = dsh_settings()
        self.raw = json.dumps(dict(json.loads(self.raw), reasoning_effort="high")).encode()
        for name in HARNESSES:
            self.run.h = name
            with self.subTest(harness=name), self.assertRaisesRegex(ValueError, "visual observation"):
                self.send()
        self.conn.request.assert_not_called()

    def test_openhands_native_auxiliary_json_never_becomes_an_answer(self):
        from agent_runtime_toolkits.remote.server import agent_trace

        self.run.h = "openhands"
        self.raw = json.dumps(dict(json.loads(self.raw), stream=False)).encode()
        with self.assertRaisesRegex(ValueError, "stream mode"):
            self.send()
        self.raw = json.dumps(dict(model="demo", messages=[], stream=False)).encode()
        self.headers.replace_header("Content-Type", "application/json")
        body = dict(choices=[dict(message={"content": "summary"}, finish_reason="stop")])
        self.response.read1.side_effect = [json.dumps(body).encode(), b""]
        row = self.send()
        self.assertTrue(row["ok"])
        self.assertEqual(self.conn.request.call_args.args[2], self.raw)
        self.assertNotIn("first_content_ns", row)
        self.assertEqual(agent_trace([row]), dict(answer=None, turns=[]))

    def test_dsh_checks_reasoning_before_forwarding(self):
        from agent_runtime_toolkits.edge.native import dsh_settings

        self.run.h = "dsh"
        self.run.plan["dsh"] = dsh_settings("deepseek")
        with self.assertRaisesRegex(ConfigError, "reasoning effort"):
            self.send()
        body = dict(json.loads(self.raw), reasoning_effort="high")
        self.raw = json.dumps(body).encode()
        with self.assertRaisesRegex(ConfigError, "thinking"):
            self.send()
        self.conn.request.assert_not_called()
        self.raw = json.dumps(dict(body, thinking={"type": "enabled"})).encode()
        self.response.read1.side_effect = [self.first + self.last, b""]
        self.assertTrue(self.send()["ok"])
        self.assertEqual(self.conn.request.call_args.args[2], self.raw)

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

    def test_dead_decoder_with_full_queue_releases_gateway(self):
        from agent_runtime_toolkits.remote import stream

        self.response.read1.side_effect = [self.first] * 140 + [self.last, b""]
        with patch.object(stream, "OBSERVER_GRACE", 0.02), patch.object(Events, "consume", return_value=None):
            row = self.send()
        self.assertEqual(row["error"], "observer_failed")
        self.assertIn(self.last, self.handler.wfile.getvalue())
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
    def test_sampling_controls_have_no_harness_hooks(self):
        from agent_runtime_toolkits.remote.calibration import configure

        base = dict(mode="fixed_sse", collection={}, model_trace={})
        for group, profile in (("S0", "off"), ("S1", "core"), ("S2", "full")):
            result = configure(base, group)
            self.assertEqual(result["collection"], {"edge_profile": profile})
            self.assertEqual(result["model_trace"], dict(route="gateway", gateway_capture=True))
        for group in ("G1", "G4"):
            with self.assertRaises(ConfigError):
                configure(base, group)

    def test_no_live_calibration(self):
        from agent_runtime_toolkits.remote.calibration import configure

        with self.assertRaises(ConfigError):
            configure({"mode": "live"}, "S0")

    def test_interference_is_independent_of_observer_and_meter_cost(self):
        from agent_runtime_toolkits.remote.calibration import compare

        off = dict(
            case="one",
            archive_ok=True,
            verified=True,
            execution_status="completed",
            tools=1,
            cpu_us=1000,
            kernel_peak_bytes=10000,
            harness_wall_ns=1000,
        )
        off.update(observer_cpu_us=2000, meter_cpu_ns=10000)
        on = dict(off, cpu_us=995, observer_cpu_us=2061, meter_cpu_ns=70000, harness_wall_ns=800)
        result = compare(off, on)
        self.assertEqual(result["status"], "within_limit")
        self.assertEqual(result["meter_status"], "exceeded")
        self.assertEqual(result["percent"]["cpu_us"], -0.5)
        self.assertAlmostEqual(result["observer_delta_percent"]["observer_cpu_us"], 6.1)
        self.assertEqual(result["meter_percent"]["incremental_meter_cpu"], 6)
        self.assertEqual(compare(off, dict(on, cpu_us=1051))["status"], "exceeded")
        self.assertEqual(compare(off, dict(on, cpu_us=1050))["status"], "within_limit")
        self.assertFalse(result["overhead_verified"])

    def test_small_samples_do_not_prove_median_bound(self):
        from agent_runtime_toolkits.remote.calibration import distribution

        self.assertIsNone(distribution([1, 2, 3, 4])["median_upper_95"])
        stats = distribution(list(range(12)))
        self.assertEqual((stats["median"], stats["median_upper_95"], stats["above_limit"]), (5.5, 9, 6))

    def test_idle_uses_meter_clock_only_inside_window(self):
        from agent_runtime_toolkits.remote.calibration import compare_idle, idle_metrics

        def sample(t, cpu, meter):
            point = {"t_mono_ns": t, "memory.current": 50, "cpu.stat": {"usage_usec": cpu}}
            return {"harness": point, "observer": point, "meter_cpu_ns": meter}

        off = idle_metrics([sample(10, 20, 1000), sample(20, 120, 1000)])
        on = idle_metrics([sample(10, 10, 9000), sample(20, 110, 15000)])
        result = compare_idle(off, on)
        self.assertEqual(result["meter_percent"]["meter_cpu"], 6)
        self.assertEqual(result["meter_status"], "exceeded")
        self.assertEqual(result["status"], "within_limit")
        del on["meter_cpu_ns"]
        self.assertEqual(compare_idle(off, on)["meter_status"], "unverified")

    def test_calibration_requires_independent_matched_pairs(self):
        from agent_runtime_toolkits.remote.calibration import pairs

        with tempfile.TemporaryDirectory() as tmp:
            def batch(name, seed, profile, control):
                path = Path(tmp, name)
                path.mkdir()
                doc = dict(mode="fixed_sse", cases={}, seed=seed, batch_id=name, control_group=control,
                           collection={"edge_profile": profile})
                (path / "plan.json").write_text(json.dumps(doc))
                (path / "batch.jsonl").write_text("")
                return path

            a, b = batch("a", 1, "off", "S0"), batch("b", 1, "full", "S2")
            c, d = batch("c", 2, "off", "S0"), batch("d", 2, "full", "S2")
            for paths in ([a, b, a, b], [a, d], [a, b, c, d], [b, a]):
                with self.subTest(paths=paths), self.assertRaises(ConfigError):
                    pairs(paths)

    def test_picoclaw_artifact_receipt_can_arrive_after_local_read(self):
        from agent_runtime_toolkits.remote.evidence import feedback_kind

        tool = dict(start_ns=2, end_ns=3, native_id=None, action="state", receipt="receipt-1")
        reqs = [
            dict(start_ns=1, request_id="mcp", ok=True, feedback=[],
                 calls=[dict(id="one", name="mcp_edge_workload", arguments='{"action":"state"}')]),
            dict(start_ns=4, request_id="read", ok=True, feedback=[],
                 calls=[dict(id="two", name="read_file", arguments='{"path":"state.txt"}')]),
            dict(start_ns=5, request_id="answer", ok=True, feedback=["receipt-1"],
                 input=dict(messages=[dict(role="tool", tool_call_id="two", content="receipt-1")])),
        ]
        chain(reqs, [tool])
        self.assertEqual((tool["tool_call_id"], tool["feedback_request"]), ("one", "answer"))
        self.assertEqual(feedback_kind(tool, reqs, "picoclaw"), "linked")

    def test_preserve_native_artifact_notice(self):
        from agent_runtime_toolkits.remote.evidence import feedback_kind

        tool = dict(tool_call_id="call", end_ns=4, feedback_request=None)
        message = dict(role="tool", tool_call_id="call", content=(
            "[MCP returned a large text result (30210 chars); omitted from model context and saved as a local artifact.]"))
        reqs = [dict(start_ns=5, input=dict(messages=[message]))]
        self.assertEqual(feedback_kind(tool, reqs, "picoclaw"), "artifact_notice")
        self.assertEqual(feedback_kind(tool, reqs, "pi"), "missing")
        message["tool_call_id"] = "other"
        self.assertEqual(feedback_kind(tool, reqs, "picoclaw"), "missing")
        message.update(tool_call_id="call", content=(
            "[MCP returned a large text result (30210 chars); omitted from model context because artifact persistence failed.]"))
        self.assertEqual(feedback_kind(tool, reqs, "picoclaw"), "artifact_failed")

    def test_phase_boundaries_and_unavailable_events(self):
        from agent_runtime_toolkits.remote.timeline import lifecycle

        meter = dict(phase_source="session", start_ns=10, end_ns=90,
                     harness_ready=dict(t_mono_ns=30, cpu_us=15), task_submit=dict(t_mono_ns=40, cpu_us=18),
                     task_done=dict(t_mono_ns=80, cpu_us=32))
        edge = dict(meter=meter, scope={"start": {"cpu.stat": {"usage_usec": 0}},
                                      "end": {"cpu.stat": {"usage_usec": 40}}})
        phases = lifecycle(edge)["phases"]
        self.assertEqual(phases["task"], {"wall_ns": 40, "cpu_us": 14})
        self.assertEqual(sum(p["wall_ns"] for p in phases.values()), 80)
        self.assertEqual(sum(p["cpu_us"] for p in phases.values()), 40)
        del meter["task_done"]
        self.assertNotIn("task", lifecycle(edge)["phases"])
        self.assertIsNone(lifecycle({}))

    def test_no_zero_denominator_pass(self):
        from agent_runtime_toolkits.remote.calibration import compare_idle

        sample = {"cpu_us": 0, "memory_bytes": 0, "sampled_peak_bytes": 0}
        row = {"harness": sample, "observer": sample}
        self.assertEqual(compare_idle(row, row)["status"], "unverified")


class FrameBridgeTests(unittest.TestCase):
    def test_reset_between_requests_closes_keep_alive(self):
        handler = FrameHandler.__new__(FrameHandler)
        handler.raw_requestline = b"POST /mcp HTTP/1.1\r\n"
        handler.close_connection = False
        handler.rfile = Mock()
        handler.rfile.readline.side_effect = ConnectionResetError
        handler.handle_one_request()
        self.assertTrue(handler.close_connection)

    def test_disconnect_writing_405_body(self):
        for method, error in (("GET", ConnectionResetError), ("DELETE", BrokenPipeError)):
            with self.subTest(method=method):
                handler = FrameHandler.__new__(FrameHandler)
                handler.rfile = Mock()
                handler.rfile.readline.side_effect = [f"{method} /mcp HTTP/1.1\r\n".encode(), b"\r\n"]
                handler.wfile = Mock()
                handler.wfile.write.side_effect = [None, error]
                handler.handle_one_request()
                self.assertTrue(handler.wfile.write.call_args_list[0].args[0].startswith(b"HTTP/1.1 405 "))
                self.assertEqual(handler.wfile.write.call_count, 2)
                self.assertTrue(handler.close_connection)

    def test_truncated_post_is_not_forwarded(self):
        handler = FrameHandler.__new__(FrameHandler)
        handler.server = SimpleNamespace(prefix="/edge", route=object())
        handler.rfile = Mock()
        handler.rfile.readline.side_effect = [
            b"POST /edge/mcp HTTP/1.1\r\n", b"Content-Length: 12\r\n", b"\r\n"
        ]
        handler.rfile.read.return_value = b"{"
        handler.wfile = Mock()
        with patch("http.client.HTTPConnection") as conn:
            handler.handle_one_request()
            conn.assert_not_called()
        self.assertTrue(handler.close_connection)

    def test_disconnect_during_reply_stops_without_reposting(self):
        from urllib.parse import urlsplit

        for path, write in (("mcp", 1), ("mcp", 2), ("v1/chat/completions", 2), ("v1/chat/completions", 3)):
            with self.subTest(path=path, write=write), patch("http.client.HTTPConnection") as conn:
                handler = FrameHandler.__new__(FrameHandler)
                url = urlsplit("http://localhost/endpoint")
                route = SimpleNamespace(model=url, tool=url, frame=None)
                handler.server = SimpleNamespace(prefix="/test", route=route, timeout_s=1)
                handler.rfile = Mock()
                handler.rfile.readline.side_effect = [
                    f"POST /test/{path} HTTP/1.1\r\n".encode(), b"Content-Length: 2\r\n", b"\r\n"
                ]
                handler.rfile.read.return_value = b"{}"
                handler.wfile = Mock()
                handler.wfile.write.side_effect = [None] * (write - 1) + [ConnectionResetError]
                upstream = conn.return_value
                response = upstream.getresponse.return_value
                response.status, response.headers = 200, {}
                response.read.return_value = b'{"result":{}}'
                response.read1.side_effect = [b"data: [DONE]\n\n", b""]
                handler.handle_one_request()
                self.assertTrue(handler.close_connection)
                self.assertEqual(handler.wfile.write.call_count, write)
                upstream.request.assert_called_once()
                upstream.close.assert_called_once()

    def test_reset_during_forwarding_propagates(self):
        handler = FrameHandler.__new__(FrameHandler)
        handler.rfile = Mock()
        handler.rfile.readline.side_effect = [b"POST /mcp HTTP/1.1\r\n", b"\r\n"]
        handler.do_POST = Mock(side_effect=ConnectionResetError)
        with self.assertRaises(ConnectionResetError):
            handler.handle_one_request()
        handler.do_POST.assert_called_once_with()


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
        text = text.replace("runs/run-all", str(self.root))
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
        self.enterContext(
            patch.object(server, "freeze", side_effect=lambda root, base, ws, env: synthetic_catalog(base))
        )
        worker = self.enterContext(patch.object(server, "Worker")).return_value
        worker.spec = dict(task="A/01", description="inspect", fixture="look", prompt="go", image=None)
        worker.exchange.return_value = dict(ok=True, start_ns=1, end_ns=2, observation="fixture")
        host = server.Host(args)
        host.ports = ports
        for name, listener in servers.items():
            listener.host, listener.role = host, name
            listener.session_lock, listener.session = threading.Lock(), None
            threading.Thread(target=listener.serve_forever, args=(0.01,), daemon=True).start()
            self.addCleanup(listener.shutdown)
        self.host = host
        self.worker = worker
        self.addCleanup(self.release_lease)
        self.control = lambda route, method="POST", body=None, headers=None: request(
            host.local("control") + route, method, body, self.key, headers
        )
        self.body = dict(
            base=host.cfg["base"],
            harness=["pi"],
            workload=["simuhome"],
            task=["A/01"],
            label="sample",
            preview=False,
        )

    def release_lease(self):
        if self.host.run and not self.host.run.done.is_set():
            uid = self.host.run.id
            self.control(f"/v1/runs/{uid}/evidence", "PUT", dict(run_id=uid, error="interrupted"))

    def test_interrupt_during_next_releases_task_for_resume(self):
        import signal
        from agent_runtime_toolkits.remote import client, server

        start = self.control("/v1/batches/continue", body=self.body)
        state = dict(batch=start["session_id"], url=self.host.local("control"),
                     key=self.key, spool=str(self.root))
        original = server.Run.open

        def interrupt_dispatch(run):
            result = original(run)
            os.kill(os.getpid(), signal.SIGINT)
            return result

        previous = signal.getsignal(signal.SIGINT)
        with patch.object(server.Run, "open", interrupt_dispatch):
            self.assertEqual(client.advance(state), 130)
        self.assertIs(signal.getsignal(signal.SIGINT), previous)
        self.assertIsNone(self.host.run)
        self.assertIsNone(self.host.batch)
        row = self.host.history[-1]
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(progress_line(row), "000001-pi-simuhome-A/01-1 interrupted")
        self.assertEqual(progress_line(dict(row, status="ok", failure_reason=None, collection_issues=["feedback"])),
                         "000001-pi-simuhome-A/01-1 ok [collection: feedback]")
        resumed = self.control("/v1/batches/continue", body=self.body)
        self.assertEqual(resumed["scheduled"], 1)
        item = self.control("/v1/batches/" + resumed["session_id"] + "/next")
        self.assertEqual(item["case"], row["case"])
        self.assertNotEqual(item["run_id"], row["run_id"])
        self.control("/v1/runs/" + item["run_id"] + "/evidence", "PUT",
                     dict(run_id=item["run_id"], error="interrupted"))

    def test_lost_next_reply_does_not_allocate_another_lease(self):
        from agent_runtime_toolkits.remote import client
        from agent_runtime_toolkits.remote.plan import request

        batch = self.control("/v1/batches/continue", body=dict(self.body, task=["A/01", "A/02"]))
        state = dict(batch=batch["session_id"], url=self.host.local("control"), key=self.key)
        received = []

        def drop_first(*args):
            received.append(request(*args))
            if len(received) == 1:
                raise ConnectionResetError()
            return received[-1]

        with patch.object(client, "request", drop_first), patch.object(client.time, "sleep"):
            item = next(client.leases(state, lambda: False))
        self.assertEqual(received, [item, item])
        uid = item["run_id"]
        self.control(f"/v1/runs/{uid}/evidence", "PUT", dict(run_id=uid, error="test"))
        self.assertEqual(len(self.host.history), 1)
        self.assertEqual(self.control("/v1/batches/" + state["batch"] + "/next")["position"], 2)

    def test_repeated_dispatch_and_upload_loss_continue_same_queue(self):
        from agent_runtime_toolkits.remote import client
        from agent_runtime_toolkits.remote.plan import request

        batch = self.control("/v1/batches/continue", body=dict(self.body, task=["A/01", "A/02", "A/03"]))
        state = dict(batch=batch["session_id"], url=self.host.local("control"), key=self.key)
        lost = 0

        def flaky(url, *args, **kwargs):
            nonlocal lost
            if url.endswith("/evidence"):
                raise ConnectionResetError()
            reply = request(url, *args, **kwargs)
            if url.endswith("/next") and lost < 3:
                lost += 1
                raise TimeoutError()
            return reply

        with patch.object(client, "request", flaky), patch.object(client.time, "sleep"):
            leases = client.leases(state, lambda: False)
            item = next(leases)
            self.assertEqual(item["position"], 2)
            folder = Path(tempfile.mkdtemp(dir=self.root))
            state.update(id=item["run_id"], folder=str(folder))
            client.upload(state, dict(run_id=state["id"], meter={"exit_code": 1}), batch=True)
            self.assertIn("meter", json.loads((folder / "pending.json").read_bytes()))
            last = next(leases)
            self.assertEqual(last["position"], 3)
            with self.host.lock:
                self.host.fail_lease("lease_expired")
            state.update(id=last["run_id"], folder=str(folder))
            self.assertEqual(client.upload(state, dict(run_id=state["id"]), batch=True)["status"], "lease_expired")
            self.assertEqual(list(leases), [])
        self.assertEqual([r["status"] for r in self.host.history],
                         ["dispatch_failed", "upload_failed", "lease_expired"])
        self.assertEqual(state["exit_status"], 1)

    def test_tool_timeout_worker_exit_and_cleanup_are_per_case(self):
        from agent_runtime_toolkits.remote.evidence import check_run
        from agent_runtime_toolkits.remote.plan import request

        batch = self.control("/v1/batches/continue", body=dict(self.body, task=["A/01", "A/02", "A/03"]))
        route = "/v1/batches/" + batch["session_id"] + "/next"
        for error, expected in ((TimeoutError(), "timeout"), (BrokenPipeError(), "environment")):
            lease = self.control(route)
            uid = lease["run_id"]
            self.worker.exchange.side_effect = error
            self.worker.close.side_effect = OSError("injected cleanup error")
            self.host.run.requests = [dict(request_id="r", session_id=uid, start_ns=1, end_ns=2, ok=True,
                                           dropped_bytes=0, estimated_usd=0, request_bytes=1, response_bytes=1,
                                           turn_id=1, calls=[], feedback=[])]
            reply = request(lease["cfg"]["tool_url"] + "/v1/tools/call", "POST", dict(action="look"))
            self.assertTrue(reply["done"])
            self.assertLessEqual(reply["start_ns"], reply["end_ns"])
            row = self.control(f"/v1/runs/{uid}/evidence", "PUT", dict(run_id=uid))
            self.assertEqual(row["status"], expected)
            self.assertTrue(check_run(self.host.path, self.host.plan, row)["archive_ok"])
        self.worker.close.side_effect = self.worker.exchange.side_effect = None
        self.assertIn("cfg", self.control(route))

    def test_bad_meter_cannot_wedge_the_batch(self):
        from agent_runtime_toolkits.remote.evidence import check_run

        batch = self.control("/v1/batches/continue", body=dict(self.body, task=["A/01", "A/02"]))
        route = "/v1/batches/" + batch["session_id"] + "/next"
        uid = self.control(route)["run_id"]
        meter = dict(phase_source="session", start_ns=10, end_ns=11, task_submit={"t_mono_ns": 5},
                     harness_ready={"t_mono_ns": 12})
        row = self.control(f"/v1/runs/{uid}/evidence", "PUT", dict(run_id=uid, meter=meter))
        self.assertEqual(row["execution_status"], "failed")
        self.assertIn("decode", row["collection_issues"])
        self.assertTrue(check_run(self.host.path, self.host.plan, row)["archive_ok"])
        self.assertIn("cfg", self.control(route))

    def test_timeout_preserves_lease_and_next_task(self):
        batch = self.control("/v1/batches/continue", body=dict(self.body, task=["A/01", "A/02"]))
        route = "/v1/batches/" + batch["session_id"] + "/next"
        item = self.control(route)
        self.assertEqual(item["lifecycle"], "isolated")
        self.assertEqual(self.host.plan["timeout_s"], 900)
        uid = item["run_id"]
        first = self.control(f"/v1/runs/{uid}/evidence", "PUT",
                             dict(run_id=uid, error="timeout", timeout_stage="task"))
        self.assertEqual((first["status"], first["failure_stage"]), ("timeout", "task"))
        self.worker.expire.assert_called_once()
        self.worker.exchange.assert_not_called()
        second = self.control(route)
        self.assertNotEqual(uid, second["run_id"])
        self.worker.exchange.side_effect = TimeoutError()
        uid = second["run_id"]
        last = self.control(f"/v1/runs/{uid}/evidence", "PUT", dict(run_id=uid))
        self.assertEqual((last["status"], last["failure_stage"]), ("timeout", "finalize"))
        self.assertTrue(self.control(route)["complete"])

    def test_upload_retry_during_finalization_returns_same_ack(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from agent_runtime_toolkits.remote.client import upload

        batch = self.control("/v1/batches/continue", body=self.body)
        route = "/v1/batches/" + batch["session_id"] + "/next"
        item = self.control(route)
        uid = item["run_id"]
        started = threading.Event()

        def slow_finalize(**kwargs):
            started.set()
            threading.Event().wait(1.4)
            return {"data": {}}

        self.worker.exchange.side_effect = slow_finalize
        evidence = dict(run_id=uid, error="test")
        folder = Path(tempfile.mkdtemp(dir=self.root))
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.control, f"/v1/runs/{uid}/evidence", "PUT", evidence)
            self.assertTrue(started.wait(3))
            upload(dict(id=uid, folder=folder, key=self.key, url=self.host.local("control"),
                        upload_timeout_s=item["upload_timeout_s"]), evidence)
            self.assertEqual(self.host.history, [first.result()])
        self.assertFalse(folder.exists())
        self.worker.exchange.assert_called_once()
        self.assertTrue(self.control(route)["complete"])

    def test_auth_preview_and_idempotent_upload(self):
        from agent_runtime_toolkits.remote.plan import request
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
        self.worker.exchange.assert_called_once()
        with self.assertRaises(ConfigError):
            request(item["cfg"]["url"] + "/v1/tools/call", "POST", dict(action="look"))
        uid = item["run_id"]
        path = f"/v1/runs/{uid}/evidence"
        evidence = encode(dict(run_id=uid, error="test"))
        row = self.control(path, "PUT", evidence)
        self.assertEqual(row, self.control(path, "PUT", evidence))
        self.assertTrue(self.control(route)["complete"])
        self.worker.close.assert_called_once()
        with self.assertRaises(ConfigError):
            request(url, "POST", dict(action="look"))
        folder = self.root / "sample"
        opts = SimpleNamespace(
            require_all=False,
            require_grid=False,
            require_cgroup=False,
            scores_root=None,
            evaluation_group=None,
        )
        self.assertEqual(report(folder, opts)["verified_archives"], 1)
        (folder / row["reference"] / "tools.jsonl").unlink()
        self.assertEqual(report(folder, opts)["statuses"], {"archive": 1})
        (folder / "batch.jsonl").write_bytes(b"")
        self.assertEqual(report(folder, opts)["not_started"], [item["case"]])
