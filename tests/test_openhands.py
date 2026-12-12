"""OpenHands adapter checks and opt-in local SDK / Docker integration."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harness_runner import run_harness
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.config import load_harness_config


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs/harnesses/openhands.toml"


class OpenHandsTests(unittest.TestCase):
    def test_workspaces_and_models(self):
        cfg = load_harness_config(CONFIG)
        adapter = get_adapter(cfg.harness_id)
        args = dict(workspace=Path("/private/task"), runtime_dir=Path("/run/oh"), run_id="test", config=cfg)
        smoke = json.loads(adapter.render_config(cfg.agent_config, **args))
        self.assertIn("--mount", smoke["dockerArgs"])
        self.assertEqual(set(smoke["models"]), {p.model_name for p in cfg.model_profiles.values()})
        for cwd in ("/testbed", "/app"):
            data = json.loads(adapter.render_config(cfg.agent_config, container_cwd=cwd, **args))
            self.assertEqual(data["cwd"], cwd)
            self.assertNotIn("--mount", data["dockerArgs"])
            self.assertNotIn("--env", data["dockerArgs"])
            self.assertIn("--network=none", data["dockerArgs"])
            self.assertIn("agent-runtime-toolkits.role=openhands-task", data["dockerArgs"])
        with TemporaryDirectory() as tmp:
            bad = Path(tmp) / "models.json"
            bad.write_text("{}")
            with self.assertRaises(ConfigError):
                adapter.render_config(bad, **args)
            with self.assertRaises(ConfigError):
                adapter.inspect_source(Path(tmp))


class Fixture(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.requests.append(body)
        step = len(self.server.requests)
        command = ('test -z "$ART_OPENHANDS_KEY$BIGMODEL_API_KEY$ART_BOUNDARIES" && '
                   'printf OK > RESULT.txt && cat RESULT.txt')
        name, args = ("shell", {"command": command}) if step == 1 else ("finish", {"message": "Done"})
        call = {"id": f"call-{step}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        response = {"id": f"test-{step}", "object": "chat.completion", "model": body["model"],
                    "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())


@unittest.skipUnless(os.getenv("ART_TEST_OPENHANDS_DOCKER") == "1", "requires Docker and OpenHands SDK")
class OpenHandsIntegration(unittest.TestCase):
    def test_sdk(self):
        self.run_fixture(4, 0.05, "finished")

    def test_step_limit(self):
        self.run_fixture(1, 0.05, "MaxIterationsReached")

    def test_cost_limit(self):
        self.run_fixture(4, 0.000001, "MaxBudgetReached")

    def run_fixture(self, steps, cost, reason):
        expected = "Completed" if reason == "finished" else "LimitsExceeded"
        with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Fixture) as server:
            root = Path(tmp)
            cfg = root / "configs/harnesses/openhands.toml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(CONFIG.read_text().replace("../../../harnesses/openhands", str(ROOT.parent / "harnesses/openhands"))
                           .replace("model_step_limit = 4", f"model_step_limit = {steps}")
                           .replace("model_cost_limit = 0.05", f"model_cost_limit = {cost}"))
            models = cfg.parent / "agents/openhands.json"
            models.parent.mkdir()
            settings = json.loads((CONFIG.parent / "agents/openhands.json").read_bytes())
            for entry in settings.values():
                entry["base_url"] = f"http://127.0.0.1:{server.server_port}/v1"
            models.write_text(json.dumps(settings))
            (root / ".env").write_text("MODEL_API_KEY_ENV=BIGMODEL_API_KEY\nBIGMODEL_API_KEY=local-fixture-only\n")
            server.requests = []
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, NO_PROXY="127.0.0.1"):
                    run = run_harness(cfg, root / "runs")
            finally:
                server.shutdown()
                thread.join()
            archive = RunArchive.open(root / "runs", run["reference"])
            instance = archive.path / "instances/openhands"
            native = instance / "native"
            result = run["result"]
            self.assertEqual(result["execution_status"], "completed", (native / "stderr.log").read_text()[-2400:])
            self.assertEqual(result["validation_status"], "passed", (native / "events.jsonl").read_text()[-1200:])
            self.assertEqual(result["collection_status"], "complete", result)
            receipt = json.loads((native / "exit.json").read_bytes())
            self.assertGreater(receipt["cost"], 0)
            self.assertEqual(receipt["reason"], reason)
            self.assertEqual(receipt["turns"], len(server.requests))
            self.assertEqual(get_adapter("openhands").exit_status(native), expected)
            self.assertEqual(len(server.requests), 2 if expected == "Completed" else 1)
            self.assertEqual(server.requests[0]["model"], "glm-5.3-flash")
            self.assertEqual({tool["function"]["name"] for tool in server.requests[0]["tools"]}, {"shell", "finish"})
            if expected == "Completed":
                self.assertIn("OK", str(server.requests[1]["messages"][-1]["content"]))
            trace = result["coverage"]["trace"]
            self.assertEqual(trace["model_request_count"], len(server.requests))
            self.assertEqual(trace["tool_snapshot_pairs"], 1)
            self.assertEqual(trace["docker_exec_matched"], 1)
            self.assertEqual(trace["tool_proposed_matched"], 1)
            for file in archive.path.rglob("*"):
                if file.is_file():
                    self.assertNotIn(b"local-fixture-only", file.read_bytes(), str(file))
            archive.verify()
