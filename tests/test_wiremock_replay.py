import hashlib
import json
import re
import unittest

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.replay.codex import codex_request_pattern
from agent_runtime_toolkits.replay.wiremock import RESPONSES_ROUTE, ROUTE, _model_service_evidence, _response_frames, _static_mappings


class WireMockFixtureTests(unittest.TestCase):
    def fixture(self):
        frame = {
            "choices": [{"delta": {"tool_calls": [{"index": 0}]}}],
            "usage": {"prompt_tokens": 19, "completion_tokens": 3, "total_tokens": 22},
        }
        return {
            "id": "00000000-0000-4000-8000-000000000000",
            "request": {
                "method": "POST",
                "url": "/v1/chat/completions",
                "bodyPatterns": [{"equalToJson": '{"stream":true,"messages":[]}'}],
            },
            "response": {
                "status": 200,
                "headers": {"Content-Type": "text/event-stream", "Transfer-Encoding": "chunked"},
                "body": f"data: {json.dumps(frame)}\r\n\r\ndata: [DONE]\r\n\r\n",
            },
        }

    def test_retains_raw_stream_and_enforces_strict_json(self):
        original = self.fixture()
        [mapping] = _static_mappings([original])
        self.assertEqual(mapping["response"]["body"], original["response"]["body"])
        self.assertEqual(mapping["response"]["headers"], {"Content-Type": "text/event-stream"})
        self.assertFalse(mapping["request"]["bodyPatterns"][0]["ignoreArrayOrder"])
        receipt = _response_frames(mapping["response"]["body"])
        self.assertEqual(receipt["tool_call_indices"], [0])
        self.assertEqual(receipt["usage"]["total_tokens"], 22)
        self.assertTrue(receipt["terminated"])

    def test_rejects_proxy_body_and_incomplete_stream(self):
        fixture = self.fixture()
        fixture["response"]["proxyBaseUrl"] = "http://example.invalid"
        with self.assertRaises(ConfigError):
            _static_mappings([fixture])

        fixture = self.fixture()
        fixture["response"]["body"] = fixture["response"]["body"].replace("data: [DONE]", "")
        with self.assertRaises(ConfigError):
            _static_mappings([fixture])

    def test_responses_terminal_usage(self):
        output = {"type": "response.output_item.done", "output_index": 0, "item": {"type": "function_call"}}
        complete = {"type": "response.completed", "response": {"status": "completed", "usage": {"total_tokens": 15}}}
        body = "".join(f"event: {item['type']}\ndata: {json.dumps(item)}\n\n" for item in (output, complete))
        receipt = _response_frames(body, RESPONSES_ROUTE)
        self.assertTrue(receipt["terminated"])
        self.assertEqual(receipt["usage"]["total_tokens"], 15)
        self.assertEqual(receipt["tool_call_indices"], [0])

    def test_provider_timing_preserves_overlapping_request_durations(self):
        fixture = self.fixture()
        digest = hashlib.sha256(fixture["response"]["body"].encode("utf-8")).hexdigest()
        rows = [
            {"response_body_sha256": digest, "received_unix_ms": start, "timing": {"totalTime": 20}, "status": 200}
            for start in (100, 110)
        ]
        provider = _model_service_evidence([fixture], rows, ROUTE, "replay")
        self.assertEqual(provider["source"], "wiremock_local_replay")
        self.assertEqual(provider["timing"]["model_service_wall_sum_ms"], 40)
        self.assertEqual(provider["timing"]["model_service_wall_union_ms"], 30)
        self.assertEqual(provider["attempts"][0]["total_tokens"], 22)

    def test_codex_matching_preserves_tool_semantics(self):
        recorded_id = "00000000-0000-4000-8000-000000000000"
        new_id = "11111111-1111-4111-8111-111111111111"
        environment = "<environment_context>\n  <current_date>2026-12-06</current_date>\n</environment_context>"
        stdout = "Chunk ID: ab321c\nWall time: 0.0000 seconds\nProcess exited with code 0\nOutput:\n3\n"
        body = {
            "prompt_cache_key": recorded_id, "client_metadata": {"session_id": recorded_id},
            "input": [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": environment}]},
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Create result.txt"}]},
                {"type": "function_call", "name": "exec_command", "call_id": "call_42"},
                {"type": "function_call_output", "call_id": "call_42", "id": "fco_" + recorded_id, "output": stdout},
            ],
        }
        matched = json.loads(codex_request_pattern(body))
        prefix = "${json-unit.regex}"
        self.assertRegex(new_id, matched["prompt_cache_key"].removeprefix(prefix))
        self.assertTrue(re.fullmatch(matched["input"][0]["content"][0]["text"].removeprefix(prefix),
                                     environment.replace("2026-12-06", "2026-12-07")))
        self.assertEqual(matched["input"][1]["content"][0]["text"], "Create result.txt")
        self.assertEqual(matched["input"][-1]["call_id"], "call_42")
        pattern = matched["input"][-1]["output"].removeprefix(prefix)
        new_stdout = stdout.replace("ab321c", "ff432d").replace("0.0000", "0.0131")
        self.assertTrue(re.fullmatch(pattern, new_stdout))
        self.assertIsNone(re.fullmatch(pattern, new_stdout.replace("Output:\n3", "Output:\n8")))


if __name__ == "__main__":
    unittest.main()
