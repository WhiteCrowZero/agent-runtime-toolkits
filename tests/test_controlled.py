"""Offline checks for controlled launch budgets and the single-frame boundary."""

import json
from pathlib import Path
import tempfile
import tomllib
from types import SimpleNamespace
import unittest

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.remote.comparison import check_decision, normalize, read_comparison, verify_frame
from agent_runtime_toolkits.remote.evidence import review_comparison
from agent_runtime_toolkits.remote.frame_bridge import attach


class Controlled(unittest.TestCase):
    def setUp(self):
        self.path = Path("configs/controlled.toml")
        self.cfg = read_comparison(self.path)
        self.plan = dict(comparison=self.cfg, provider_protocol="deepseek")

    def test_manifests_share_one_policy(self):
        for manifest in sorted(self.path.parent.glob("*.toml")):
            if manifest == self.path:
                continue
            config = tomllib.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(config["experiment"]["comparison_file"], str(self.path))
            self.assertIn(config["experiment"]["model"], config["models"])
            for profile in config["models"].values():
                self.assertNotIn("zeroclaw_context_window", profile)
        self.assertEqual(self.cfg["context_window"], 131072)
        self.assertEqual(self.cfg["idle_timeout_s"], 600)

    def test_invalid_budgets(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / "controlled.toml"
            for key, value in (("temperature", "nan"), ("max_output_tokens", "131072"),
                               ("max_tool_iterations", "10"), ("alfworld_frames", "2")):
                text = self.path.read_text().replace(f"{key} = {self.cfg[key]}", f"{key} = {value}")
                path.write_text(text)
                with self.subTest(key=key), self.assertRaises(ConfigError):
                    read_comparison(path)

    def test_no_conflicting_defaults(self):
        body = dict(max_tokens=700, max_completion_tokens=123, temperature=0.7, stream=True,
                    tools=[dict(function=dict(name=name)) for name in ("reaction", "workload")])
        normalize(body, self.plan)
        self.assertNotIn("max_completion_tokens", body)
        self.assertEqual(body["max_tokens"], self.cfg["max_output_tokens"])
        self.assertEqual(body["temperature"], self.cfg["temperature"])
        self.assertEqual(body["thinking"], {"type": "enabled"})
        self.assertEqual([t["function"]["name"] for t in body["tools"]], ["reaction", "workload"])
        normalize(body, dict(self.plan, provider_protocol="openai"))
        self.assertNotIn("max_tokens", body)
        self.assertNotIn("thinking", body)
        self.assertEqual(body["max_completion_tokens"], self.cfg["max_output_tokens"])

    def test_local_only_request_preserves_native_tool_choice(self):
        body = dict(tools=[dict(function=dict(name="read_file"))], tool_choice="required")
        normalize(body, self.plan)
        self.assertEqual(body["tools"], [dict(function=dict(name="read_file"))])
        self.assertEqual(body["tool_choice"], "required")

    def test_only_latest_observation(self):
        history = [dict(role="user", content="goal"), dict(role="assistant", content="look"),
                   dict(role="tool", content="receipt-1 feedback and commands")]
        messages = history.copy()
        attach(messages, dict(data="current"))
        body = dict(messages=messages)
        self.assertTrue(verify_frame(body, dict(data="current"), "receipt-1"))
        self.assertFalse(verify_frame(body, dict(data="previous"), "receipt-1"))
        self.assertFalse(verify_frame(body, dict(data="current"), "receipt-2"))
        self.assertNotIn("image_url", json.dumps(history))
        self.assertEqual(messages[:-1], history)
        attach(messages, dict(data="current"))
        self.assertFalse(verify_frame(body, dict(data="current"), "receipt-1"))

    def test_archive_rejects_stale_frame_even_with_matching_receipt(self):
        body = dict(messages=[dict(role="user", content=[
            dict(type="text", text="r"), dict(type="image_url", image_url=dict(image_ref="new"))])])
        normalize(body, self.plan)
        row = dict(input=body, decision=1, start_ns=3, attempt=1, role="agent", frame_receipt="r")
        tools = [dict(end_ns=2, receipt="r", observation=dict(image=dict(image_ref="new")))]
        review_comparison(self.plan, [row, dict(row, attempt=2)], tools, dict(image_ref="old"))
        body["messages"][0]["content"][1]["image_url"]["image_ref"] = "old"
        with self.assertRaises(ValueError):
            review_comparison(self.plan, [row], tools, dict(image_ref="old"))

    def test_decisions_have_headroom_above_environment_steps(self):
        run = SimpleNamespace(plan=self.plan, w="alfworld-visual", decisions=49)
        self.assertIsNone(check_decision(run))
        run.decisions = self.cfg["alfworld_max_decisions"]
        self.assertEqual(check_decision(run), "decision_limit")
        run.w = "simuhome"
        run.decisions = self.cfg["max_tool_iterations"]
        self.assertEqual(check_decision(run), "iteration_limit")
