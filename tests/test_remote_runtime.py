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
