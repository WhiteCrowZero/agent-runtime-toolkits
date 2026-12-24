import http.client
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.edge import gateway, runner, report
from agent_runtime_toolkits.edge.collection import Capture
from agent_runtime_toolkits.edge.model import ModelConfig


def request(stream=True):
    return dict(stream=stream, model="gpt-4o", messages=[dict(role="user", content="exercise")],
                tools=[{"function": {"name": "workload"}}, {"function": {"name": "shell"}}])


def config():
    return ModelConfig("gpt-4o", "openai", "http://127.0.0.1:1/v1", 2.5, 10, "test")


class StreamingBridge(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.capture = Capture(self.path, "test", "pi", "standard", None)
        worker = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(
            b'{"ok":true,"observation":"rooms","start_ns":12,"end_ns":13}\n'))
        with patch.object(gateway.ThreadingHTTPServer, "__init__", return_value=None), \
                patch.object(gateway.Gateway, "server_port", 1, create=True):
            self.g = gateway.Gateway(self.capture, worker, "get_rooms", config(), "private")

    @patch.object(gateway, "upstream")
    def test_nonstreaming_and_json_are_blocked(self, upstream):
        with self.assertRaisesRegex(ValueError, "Non-streaming"):
            list(self.g.stream(request(False)))
        upstream.assert_not_called()
        self.assertEqual(self.g.turns, 0)

    @patch.object(http.client, "HTTPConnection")
    def test_wire_contract(self, connection):
        client = connection.return_value
        response = client.getresponse.return_value
        response.status = 200
        response.headers.get_content_type.return_value = "application/json"
        with self.assertRaisesRegex(ValueError, "Expected SSE"):
            list(gateway.upstream(config(), "test", request(), None))
        body = json.loads(client.request.call_args.kwargs["body"])
        self.assertIs(body["stream"], True)
        response.headers.get_content_type.return_value = "text/event-stream"
        response.__iter__.return_value = iter([b'data: {"choices":[]}\n'])
        with self.assertRaisesRegex(ConnectionError, "Truncated"):
            list(gateway.upstream(config(), "test", request(), None))

    @patch.object(gateway.time, "sleep")
    @patch.object(gateway, "upstream")
    def test_three_attempts_one_execution_feedback_and_time_units(self, upstream, sleep):
        def failed():
            yield {"choices": [dict(delta=dict(role="assistant"))]}
            raise ConnectionError("early stream failure")

        upstream.side_effect = [ConnectionError(), failed(),
                                gateway.fixed(request(), "get_rooms", False),
                                gateway.fixed(request(), "get_rooms", True)]
        first = list(self.g.stream(request()))
        self.assertEqual(len(first), 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(upstream.call_count, 3)
        self.assertEqual(upstream.call_args.args[2]["tools"], request()["tools"])
        data = self.g.tool(dict(action="get_rooms"))
        req = request()
        req["messages"].append(dict(role="tool", content=json.dumps(data)))
        list(self.g.stream(req))
        self.assertEqual(json.loads(self.g.worker.stdin.getvalue()), dict(op="step", action="get_rooms"))
        self.assertEqual((self.g.calls, self.g.feedback), (1, 1))
        self.assertTrue(self.g.finished)
        rows = [json.loads(s) for s in (self.capture.path / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["attempt"] for r in rows], [1, 2, 3, 1])
        for row in rows:
            self.assertNotIn("private", str(row))
        spans = [json.loads(s) for s in (self.capture.path / "observer.jsonl").read_text(encoding="utf-8").splitlines()]
        first_request = next(s for s in spans if s.get("phase") == "model_request" and s["attempt"] == 3)
        self.assertEqual(first_request["first_content_ns"], rows[2]["first_content_ns"] - rows[2]["start_ns"])

    @patch.object(gateway.time, "sleep")
    @patch.object(gateway, "upstream", side_effect=ConnectionError)
    def test_exhausted_does_not_execute(self, upstream, sleep):
        with self.assertRaises(ConnectionError):
            list(self.g.stream(request()))
        self.assertEqual((upstream.call_count, sleep.call_count, self.g.calls), (3, 2, 0))

    @patch.object(gateway, "upstream")
    def test_no_replay_after_visible_event(self, upstream):
        def broken():
            yield {"choices": [dict(delta=dict(content="hello"))]}
            raise ConnectionError("broken")

        upstream.return_value = broken()
        with self.assertRaises(ConnectionError):
            list(self.g.stream(request()))
        upstream.assert_called_once()

    @patch.object(gateway, "upstream")
    def test_charged_turn_stops_at_cost_boundary(self, upstream):
        self.g.budget = .00001
        upstream.return_value = gateway.fixed(request(), "get_rooms", False)
        with self.assertRaisesRegex(RuntimeError, "Cost"):
            list(self.g.stream(request()))
        with self.assertRaisesRegex(RuntimeError, "Cost"):
            self.g.tool({"action": "get_rooms"})
        self.assertEqual(self.g.calls, 0)

    @patch.object(gateway, "upstream")
    def test_duplicate_and_unsolicited_tools_never_reach_worker(self, upstream):
        upstream.return_value = gateway.fixed(request(), "get_rooms", False)
        with self.assertRaisesRegex(ValueError, "Unknown"):
            self.g.tool(dict(action="get_rooms"))
        list(self.g.stream(request()))
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            self.g.tool(dict(action="unexpected"))
        self.g.tool(dict(action="get_rooms"))
        with self.assertRaisesRegex(ValueError, "already dispatched"):
            self.g.tool(dict(action="get_rooms"))
        self.assertEqual(json.loads(self.g.worker.stdin.getvalue()), dict(op="step", action="get_rooms"))

    @patch.object(gateway, "upstream")
    def test_local_tool_needs_no_workload_dispatch(self, upstream):
        call = dict(id="local", function=dict(name="shell", arguments="{}"))
        upstream.return_value = [dict(choices=[dict(delta=dict(tool_calls=[call]), finish_reason="tool_calls")])]
        list(self.g.stream(request()))
        self.assertEqual(self.g.pending, [])
        self.assertEqual(self.g.worker.stdin.getvalue(), b"")

    @patch.object(gateway, "upstream")
    def test_split_tool_id_and_name(self, upstream):
        def chunks():
            for part in (dict(id="one"), dict(function=dict(name="work")), dict(function=dict(name="load"))):
                yield {"choices": [dict(delta=dict(tool_calls=[part]))]}
            yield {"choices": [dict(delta={}, finish_reason="tool_calls")]}
        upstream.return_value = chunks()
        list(self.g.stream(request()))
        self.assertEqual(self.g.pending, ["one"])

    @patch.object(gateway.time, "sleep")
    @patch.object(gateway, "upstream")
    def test_failed_attempt_usage_counts_before_retry(self, upstream, sleep):
        self.g.budget = .00001
        def interrupted():
            yield dict(choices=[], usage=dict(prompt_tokens=100, completion_tokens=10))
            raise ConnectionError("truncated")
        upstream.side_effect = interrupted(), gateway.fixed(request(), "get_rooms", False)
        with self.assertRaisesRegex(RuntimeError, "Cost"):
            list(self.g.stream(request()))
        self.assertAlmostEqual(self.g.cost, .00035)
        self.assertEqual(upstream.call_count, 1)

    @patch.object(gateway, "upstream")
    def test_invalid_usage_fails_with_budget(self, upstream):
        self.g.budget = 1
        events = list(gateway.fixed(request(), "get_rooms", False))
        events[-1]["usage"]["prompt_tokens"] = -100
        upstream.return_value = events
        with self.assertRaisesRegex(ValueError, "Missing usage"):
            list(self.g.stream(request()))
        self.assertFalse(self.g.cost_known)
        self.assertEqual(self.g.cost, 0)

    def test_batch_failure_is_not_a_pass(self):
        args = SimpleNamespace(diagnostic_root_pid=True, timeout=None, budget=None, live=False, output=self.path / "matrix",
                               harness=["pi", "dsh"], workload=["simuhome", "tau2-bench"],
                               lab=self.path, task=[1, 2], profile="standard")
        with patch("builtins.print"):
            self.assertEqual(runner.main(args), 1)
        rows = [json.loads(s) for s in (args.output / "batch.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 8)
        for row in rows:
            self.assertFalse(row["ok"])
            self.assertEqual(row["collection_status"], "incomplete")
            RunArchive.open(args.output, row["reference"]).verify()


class MatrixIntegrity(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.args = SimpleNamespace(diagnostic_root_pid=True, timeout=None, budget=None, live=False, output=self.path / "batch",
                                    harness=["pi"], workload=["simuhome"], lab=self.path, task=[1],
                                    profile="standard", resume=False)

    def test_current_matrix_and_minimal_dsh(self):
        self.assertEqual(set(runner.HARNESSES), {"pi", "openhands", "dsh", "oh-my-pi", "zeroclaw", "picoclaw"})
        self.assertEqual(set(runner.WORKLOADS), {"simuhome", "tau2-bench", "alfworld-visual"})
        cmd = runner.harness("dsh", self.path, self.path, {"model": "test", "url": "http://localhost"}, {})
        self.assertEqual(cmd[-1], "sdk-minimal")
        patch = json.loads((self.path / "profile.yml").read_text())
        self.assertEqual({row["id"] for row in patch if row.get("disabled")}, {"llm-deepseek"})
        fs = next(row["config"] for row in patch if row.get("id") == "tool-fs")
        self.assertEqual(fs, dict(read=True, readImage=True, write=True, edit=True))
        self.assertEqual({row["id"] for row in patch[-1]["insert"]}, {"llm-pi-ai", "edge-tools"})
        self.assertEqual(json.loads((self.path / "bridge.json").read_text())["dsh"]["reasoning_effort"], "high")
        for protocol, dialect in (("deepseek", "deepseek"), ("bigmodel", "zai"), ("openai", "openai")):
            with self.subTest(protocol=protocol):
                cfg = dict(model="test", url="http://localhost", dsh=runner.native.dsh_settings(protocol))
                runner.harness("dsh", self.path, self.path, cfg, {})
                profile = json.loads((self.path / "profile.yml").read_text())
                provider = profile[-1]["insert"][0]["config"]["providers"]["edge"]
                self.assertEqual(provider["reasoning"], "high")
                self.assertEqual(provider["models"][0]["reasoningEfforts"], {"high": "high"})
                self.assertEqual(provider["compat"]["thinkingFormat"], dialect)
                self.assertTrue(provider["compat"]["supportsReasoningEffort"])

    def test_refuse_duplicate_or_ambiguous_axes(self):
        for values in (["pi", "pi"], ["pi", "all"]):
            self.args.harness = values
            with self.assertRaises(ConfigError):
                runner.main(self.args)
        self.assertFalse(self.args.output.exists())

    def test_refuse_billable_resume_before_reading_keys(self):
        self.args.live = self.args.resume = True
        with patch.object(runner, "load_model") as load, self.assertRaises(ConfigError):
            runner.main(self.args)
        load.assert_not_called()

    @patch("builtins.print")
    def test_resume_failed_retains_attempt_and_checks_plan(self, _):
        self.assertEqual(runner.main(self.args), 1)
        self.args.resume = True
        self.assertEqual(runner.main(self.args), 1)
        self.assertEqual(len(list(self.args.output.glob("*/**/manifest.json"))), 2)
        self.assertEqual(len(list(self.args.output.glob("batch-*.jsonl"))), 1)
        self.args.task = [2]
        with self.assertRaises(ConfigError):
            runner.main(self.args)

    def test_report_rejects_previous_or_unversioned_plans(self):
        for plan in ({}, {"layout_version": runner.VERSION - 1}):
            (self.path / "plan.json").write_bytes(gateway.encode(plan))
            result = report.check([self.path])
            self.assertFalse(result["ok"])
            self.assertIn("Expected Edge plan layout", result["errors"][0]["reason"])

    def test_report_rejects_partial_or_corrupt_batch(self):
        plan = dict(layout_version=runner.VERSION, cases={"001": ["pi", "simuhome", 1]})
        (self.path / "plan.json").write_bytes(gateway.encode(plan))
        for raw in (b"", b'{"case":', b"[]", b"{}", b'{"case":"001","reference":null}'):
            (self.path / "batch.jsonl").write_bytes(raw)
            outcome = report.check([self.path])
            self.assertFalse(outcome["ok"])
            self.assertTrue(outcome["errors"])

    def test_reject_mismatched_counters(self):
        root = self.path / "resources"
        root.mkdir()
        samples = root / "light.jsonl"
        gateway.append(samples, dict(t_mono_ns=1, read_duration_ns=1, pid=3, start_ticks=5,
                                     scope="root_pid", rss_bytes=10, cpu_us=3))
        receipt = report.summarize_light(samples, 0, 10, 200)
        receipt.update(scope="root_pid", written_bytes=samples.stat().st_size, sampled_peak_bytes=11)
        with self.assertRaisesRegex(ArchiveError, "light samples"):
            report.verify_samples(self.path, {"light": receipt}, "root_pid", {"interval_ms": 200})

    def test_reject_response_without_matching_invocation(self):
        call = dict(event_id="e", request_id="1-1", tool="look", turn_id=1,
                    next_context_event_id="c", observation_bytes=1)
        tool = dict(id="a", turn=1, action="look", ok=True, start_ns=2, end_ns=3, observation_bytes=1)
        events = {"e": dict(status="ok", phase="tool_execute", origin_t=dict(start_ns=2, end_ns=3))}
        context = {"c": dict(request_id="2-1")}
        requests = {"1-1": dict(ok=True), "2-1": dict(feedback=["b"])}
        with self.assertRaisesRegex(ArchiveError, "Unlinked"):
            report.verify_tool(call, tool, context, requests, events, {}, False)


@unittest.skipUnless(os.environ.get("ART_EDGE_INTEGRATION") == "1", "needs native SDK and workload checkouts")
class EdgeIntegration(unittest.TestCase):
    def test_resume_only_invalid_with_real_sdk(self):
        with tempfile.TemporaryDirectory() as tmp, patch("builtins.print"):
            path = Path(tmp) / "matrix"
            args = SimpleNamespace(diagnostic_root_pid=True, timeout=None, budget=None, live=False, output=path,
                                   harness=["zeroclaw"], workload=["simuhome"], lab=Path(".."),
                                   task=[1, 2], profile="standard", resume=False)
            self.assertEqual(runner.main(args), 0)
            before = list(report.read_rows(path / "batch.jsonl"))
            self.assertTrue(report.check([path], require_grid=True)["ok"])
            self.assertFalse(report.check([path], require_all=True)["ok"])
            self.assertFalse(report.check([path, path], require_grid=True)["ok"])
            if args.diagnostic_root_pid:
                self.assertFalse(report.check([path], require_cgroup=True)["ok"])
            (path / before[1]["reference"] / "tools.jsonl").write_bytes(b"")
            self.assertFalse(report.check([path])["ok"])
            args.resume = True
            self.assertEqual(runner.main(args), 0)
            after = list(report.read_rows(path / "batch.jsonl"))
            self.assertEqual(before[0], after[0])
            self.assertNotEqual(before[1]["reference"], after[1]["reference"])
            self.assertTrue(report.check([path], require_grid=True)["ok"])

    def test_native_collection_and_missing_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(diagnostic_root_pid=True, timeout=None, budget=None, profile="standard")
            result = runner.run(Path("..").resolve(), Path(tmp), "integration", "zeroclaw",
                                "simuhome", 1, args, None, None)
            self.assertTrue(result["ok"], result.get("error"))
            archive = RunArchive.open(Path(tmp), result["reference"])
            archive.verify()
            self.assertEqual(report.case_summary(archive)["calls"], 1)
            trace = result["coverage"]["trace"]
            self.assertEqual(trace["tool_snapshot_pairs"], 1)
            self.assertEqual(trace["context_memory"]["linked_executions"], 1)
            self.assertGreater(trace["host_full_memory_observations"], 0)
            self.assertGreater(trace["workload_full_memory_observations"], 0)
            samples = archive.path / "instances/zeroclaw/resources/workload-host-samples.jsonl"
            samples.write_bytes(b"")
            with self.assertRaises(ArchiveError):
                archive.verify()

    def test_light_dsh_preserves_gateway_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(diagnostic_root_pid=True, timeout=None, budget=None, profile="light")
            result = runner.run(Path("..").resolve(), Path(tmp), "light", "dsh", "simuhome", 1, args, None, None)
            self.assertTrue(result["ok"], result.get("error"))
            self.assertEqual(result["dsh_profile"], "sdk-minimal")
            self.assertEqual(set(result["coverage"]["collection"]["required"]), {"light", "workload", "plugin"})
            summary = report.case_summary(RunArchive.open(Path(tmp), result["reference"]))
            self.assertEqual(summary["context_links"], 1)
            self.assertEqual(summary["workload_full_memory_observations"], 0)

    @unittest.skipUnless(os.environ.get("ART_CGROUP_PARENT"), "needs a delegated cgroup v2 subtree")
    def test_dual_kernel_scopes(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(diagnostic_root_pid=False, timeout=None, budget=None, profile="standard")
            result = runner.run(Path("..").resolve(), Path(tmp), "groups", "dsh", "simuhome", 1, args, None, None)
            self.assertTrue(result["ok"], result.get("error"))
            groups = [result["coverage"][role + "_resources"] for role in ("harness", "workload")]
            self.assertNotEqual(groups[0]["path"], groups[1]["path"])
            for group in groups:
                self.assertTrue(group["verified"])
                self.assertFalse(Path(group["path"]).exists())
            archive = RunArchive.open(Path(tmp), result["reference"])
            info = report.case_summary(archive)
            self.assertEqual(info["sampled_memory_metric"], "memory.current")
            self.assertGreater(info["workload_full_memory_observations"], 0)
            self.assertGreater(info["harness_full_memory_observations"], 0)
