"""Pi configuration and optional single-task SDK/Docker integration."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.harness_runner import run_harness
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.config import load_harness_config
from agent_runtime_toolkits.harnesses.model import ModelConfig

ROOT = Path(__file__).resolve().parents[1]
MODEL = ModelConfig("team/alias", "openai", "https://gateway.example/v1", 1, 2, "env")
CONFIG = ROOT / "configs/harnesses/pi.toml"


class PiConfigTests(unittest.TestCase):
    def test_benchmark_has_no_workspace_or_key(self):
        config = load_harness_config(CONFIG)
        adapter = get_adapter(config.harness_id)
        kwargs = dict(workspace=Path("/private/workspace"), runtime_dir=Path("/run/pi"),
                      run_id="test", config=config)
        smoke = json.loads(adapter.render_config(MODEL, **kwargs))
        provider = smoke["providers"]["toolkit"]
        self.assertEqual(provider["baseUrl"], MODEL.base_url)
        self.assertEqual(provider["models"][0]["id"], MODEL.name)
        self.assertEqual(provider["apiKey"], "$ART_PI_KEY")
        self.assertIn("--mount", smoke["dockerArgs"])
        benchmark = json.loads(adapter.render_config(MODEL, container_cwd="/testbed", **kwargs))
        self.assertEqual(benchmark["cwd"], "/testbed")
        self.assertNotIn("--mount", benchmark["dockerArgs"])
        self.assertIn("--network=none", benchmark["dockerArgs"])
        self.assertNotIn("--env", benchmark["dockerArgs"])
        self.assertIn("agent-runtime-toolkits.role=pi-task", benchmark["dockerArgs"])


class PiFixture(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.routes.append((self.path, self.headers.get("Authorization")))
        self.server.requests.append(request)
        step = len(self.server.requests)
        actions = [
            ("write", {"path": "RESULT.txt", "content": "temp"}),
            ("read", {"path": "/workspace/RESULT.txt"}),
            ("edit", {"path": "RESULT.txt", "edits": [{"oldText": "temp", "newText": "OK"}]}),
            ("bash", {"command": 'test -z "$ART_PI_KEY" && test -z "$ART_BOUNDARIES" && cat RESULT.txt'}),
        ]
        calls = [{"index": i, "id": f"call-{i}", "type": "function",
                  "function": {"name": name, "arguments": json.dumps(args)}}
                 for i, (name, args) in enumerate(actions)]
        delta = {"role": "assistant", **({"tool_calls": calls} if step == 1 else {"content": "Done"})}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for part, finish in [(delta, None), ({}, "tool_calls" if step == 1 else "stop")]:
            packet = {"id": f"test-{step}", "object": "chat.completion.chunk", "model": request["model"],
                      "choices": [{"index": 0, "delta": part, "finish_reason": finish}],
                      "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}}
            self.wfile.write(f"data: {json.dumps(packet)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


@unittest.skipUnless(os.getenv("ART_TEST_PI_DOCKER") == "1", "requires Docker and a Pi checkout")
class PiIntegrationTests(unittest.TestCase):
    def test_tools_and_archive(self):
        self.run_fixture(4, "Completed")

    def test_stops_before_request_past_step_limit(self):
        self.run_fixture(1, "LimitsExceeded")

    def run_fixture(self, steps, expected):
        with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), PiFixture) as server:
            root = Path(tmp)
            cfg = root / "configs/harnesses/pi.toml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(CONFIG.read_text().replace("../../../harnesses/pi", str(ROOT.parent / "harnesses/pi"))
                           .replace("[resources]", f"model_step_limit = {steps}\n[resources]"))
            (root / ".env").write_text(
                "MODEL_API_KEY_ENV=MY_KEY\nMY_KEY=local-fixture-only\nMODEL_PROTOCOL=openai\n"
                f"MODEL_NAME=team/alias\nMODEL_BASE_URL=http://127.0.0.1:{server.server_port}\n")
            server.requests = []
            server.routes = []
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, NO_PROXY="127.0.0.1"):
                    run = run_harness(cfg, root / "runs")
            finally:
                server.shutdown()
                thread.join()
            archive = RunArchive.open(root / "runs", run["reference"])
            instance = archive.path / "instances/pi"
            result = run["result"]
            self.assertEqual(result["execution_status"], "completed",
                             ((instance / "native/stderr.log").read_text(), result))
            self.assertEqual(result["validation_status"], "passed", (instance / "native/session.jsonl").read_text())
            self.assertEqual(result["collection_status"], "complete", result)
            self.assertEqual(server.routes, [("/v1/chat/completions", "Bearer local-fixture-only")] * len(server.requests))
            self.assertEqual(server.requests[0]["model"], "team/alias")
            self.assertEqual(len(server.requests), min(steps, 2))
            if steps > 1:
                self.assertEqual(server.requests[1]["messages"][-1]["content"], "OK")
            trace = result["coverage"]["trace"]
            self.assertEqual(trace["model_request_count"], len(server.requests))
            self.assertEqual(trace["tool_snapshot_pairs"], 4)
            self.assertEqual(trace["docker_exec_matched"], 5)
            self.assertEqual(trace["tool_proposed_matched"], 4)
            calls = [json.loads(line) for line in (instance / "trace/tool-calls.jsonl").read_text().splitlines()]
            self.assertEqual(len(calls[2]["docker_exec_ids"]), 2)
            self.assertEqual(get_adapter("pi").exit_status(instance / "native"), expected)
            for file in archive.path.rglob("*"):
                if file.is_file():
                    self.assertNotIn(b"local-fixture-only", file.read_bytes(), str(file))
            archive.verify()
