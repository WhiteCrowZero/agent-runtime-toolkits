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
from agent_runtime_toolkits.edge import gateway, runner, report
from agent_runtime_toolkits.edge.collection import Capture
from agent_runtime_toolkits.harnesses.model import ModelConfig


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
    def test_three_retries_one_execution_feedback_and_time_units(self, upstream, sleep):
        def failed():
            yield {"choices": [dict(delta=dict(role="assistant"))]}
            raise ConnectionError("early stream failure")

        upstream.side_effect = [ConnectionError(), failed(), TimeoutError(),
                                gateway.fixed(request(), "get_rooms", False),
                                gateway.fixed(request(), "get_rooms", True)]
        first = list(self.g.stream(request()))
        self.assertEqual(len(first), 3)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(upstream.call_count, 4)
        self.assertEqual(len(upstream.call_args.args[2]["tools"]), 1)
        data = self.g.tool(dict(action="get_rooms"))
        req = request()
        req["messages"].append(dict(role="tool", content=json.dumps(data)))
        list(self.g.stream(req))
        self.assertEqual(self.g.worker.stdin.getvalue(), b'"get_rooms"\n')
        self.assertEqual((self.g.calls, self.g.feedback), (1, 1))
        self.assertTrue(self.g.finished)
        rows = [json.loads(s) for s in (self.capture.path / "requests.jsonl").read_text().splitlines()]
        self.assertEqual([r["attempt"] for r in rows], [1, 2, 3, 4, 1])
        for row in rows:
            self.assertNotIn("private", str(row))
        spans = [json.loads(s) for s in (self.capture.path / "observer.jsonl").read_text().splitlines()]
        first_request = next(s for s in spans if s.get("phase") == "model_request" and s["attempt"] == 4)
        self.assertEqual(first_request["first_content_ns"], rows[3]["first_content_ns"] - rows[3]["start_ns"])

    @patch.object(gateway.time, "sleep")
    @patch.object(gateway, "upstream", side_effect=ConnectionError)
    def test_exhausted_does_not_execute(self, upstream, sleep):
        with self.assertRaises(ConnectionError):
            list(self.g.stream(request()))
        self.assertEqual((upstream.call_count, sleep.call_count, self.g.calls), (4, 3, 0))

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
        list(self.g.stream(request()))
        with self.assertRaisesRegex(RuntimeError, "Cost"):
            self.g.tool({"action": "get_rooms"})
        self.assertEqual(self.g.calls, 0)

    def test_batch_failure_is_not_a_pass(self):
        args = SimpleNamespace(timeout=None, budget=None, live=False, output=self.path / "matrix",
                               harness=["pi", "dsh"], workload=["toolsandbox", "car-bench"],
                               lab=self.path, task=[1, 2], profile="standard")
        with patch("builtins.print"):
            self.assertEqual(runner.main(args), 1)
        rows = [json.loads(s) for s in (args.output / "batch.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), 8)
        for row in rows:
            self.assertFalse(row["ok"])
            self.assertEqual(row["collection_status"], "incomplete")
            RunArchive.open(args.output, row["reference"]).verify()


@unittest.skipUnless(os.environ.get("ART_EDGE_INTEGRATION") == "1", "needs native SDK and workload checkouts")
class EdgeIntegration(unittest.TestCase):
    def test_native_collection_and_missing_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(timeout=None, budget=None, profile="standard")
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
            samples = archive.path / "instances/zeroclaw/resources/workload.jsonl"
            samples.write_text("")
            with self.assertRaises(ArchiveError):
                archive.verify()
