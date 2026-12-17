"""TB2.1 policy checks and opt-in fault injection with local SDKs and no API keys."""
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harness_runner import run_harness
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.config import load_harness_config
from agent_runtime_toolkits.harnesses.model import ModelConfig
from agent_runtime_toolkits.tasks import resolve_task

ROOT = Path(__file__).resolve().parents[1]
TASK = ROOT / "configs/tasks/tb21.toml"


class RuntimePolicyTests(unittest.TestCase):
    def test_task_policy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "instruction.md").write_text("public")
            task = root / "test.toml"
            spec = TASK.read_text().replace('dataset_root = "../../../workloads/terminal-bench-2.1"',
                                             'task_dir = "."\nimage_digest = "sha256:' + '1'*64 + '"')
            source = ('[task]\nname="terminal-bench/log-summary-date-ranges"\n[agent]\ntimeout_sec=12000.0\n'
                      '[environment]\ndocker_image="fixture:1"\ncpus=1\nmemory_mb=512\n')
            for name in ("pi", "openhands"):
                cfg = load_harness_config(ROOT / f"configs/harnesses/{name}.toml")
                for policy, network in (("", "bridge"), ("true", "bridge"), ("false", "none")):
                    (root / "task.toml").write_text(source + (f"allow_internet={policy}" if policy else ""))
                    task.write_text(spec)
                    resolved = resolve_task(replace(cfg, model_step_limit=1, model_cost_limit=1), task_config=task)
                    self.assertEqual(resolved.config.task_timeout_s, 12000)
                    self.assertIsNone(resolved.config.model_step_limit)
                    self.assertIsNone(resolved.config.model_cost_limit)
                    model = ModelConfig("glm-5.3-flash", "bigmodel", "https://example.org", 1, 1, "env")
                    data = json.loads(get_adapter(name).render_config(
                        model, workspace=root, runtime_dir=root, run_id="test", config=resolved.config, container_cwd="/app"))
                    self.assertIn("--network=" + network, data["dockerArgs"])
                    self.assertIsNone(data["stepLimit"])
                    self.assertNotIn("--mount", data["dockerArgs"])
                task.write_text(spec + "\nmodel_cost_limit=2.25\n")
                self.assertEqual(resolve_task(cfg, task_config=task).config.model_cost_limit, 2.25)
                for stale in ("task_timeout_s=900", "model_step_limit=30", "model_cost_limit=nan"):
                    task.write_text(spec + "\n" + stale)
                    with self.assertRaises(ConfigError):
                        resolve_task(cfg, task_config=task)


class Faults(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.requests.append(body)
        n = len(self.server.requests)
        if self.server.mode == "nonstream":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"id":"unexpected","object":"chat.completion","choices":'
                             b'[{"index":0,"message":{"role":"assistant","content":"Done"},"finish_reason":"stop"}]}')
            return
        if self.server.mode == "exhaust" or (self.server.mode == "retry" and 2 <= n <= 4):
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"service unavailable","type":"server_error"}}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(delta, finish=None):
            row = dict(id=f"stream-{n}", model=body["model"], object="chat.completion.chunk",
                       choices=[dict(index=0, delta=delta, finish_reason=finish)])
            if finish:
                row["usage"] = dict(prompt_tokens=10, completion_tokens=5, total_tokens=15)
            self.wfile.write(f"data: {json.dumps(row)}\n\n".encode())
            self.wfile.flush()

        emit({"role": "assistant", "reasoning_content": "reasoning"})
        if self.server.mode == "interrupt":
            self.server.stop.wait(60)
            return
        shell = any(t["function"]["name"] == "shell" for t in body["tools"])
        act = n <= (31 if self.server.mode == "long" else 1)
        if act or shell:
            name = ("shell" if shell else "bash") if act else "finish"
            command = f"echo {n} >> turns.txt" if self.server.mode == "long" else "printf OK >> RESULT.txt"
            args = {"command": command} if act else {"message": "Done"}
            emit(dict(tool_calls=[dict(id=f"call-{n}", index=0, type="function",
                                       function=dict(name=name, arguments=json.dumps(args)))]))
            emit({}, "tool_calls")
        else:
            emit(dict(content="Done"))
            emit({}, "stop")
        self.wfile.write(b"data: [DONE]\n\n")


@unittest.skipUnless(os.getenv("ART_TEST_FAULTS_DOCKER") == "1", "requires local Pi, OpenHands and Docker")
class FaultTests(unittest.TestCase):
    def run_case(self, name, mode):
        with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Faults) as server:
            root = Path(tmp)
            path = Path(f"configs/harnesses/{name}.toml")
            cfg = root / path
            cfg.parent.mkdir(parents=True)
            source = (ROOT / path).read_text().replace("../../../harnesses", str(ROOT.parent / "harnesses"))
            if mode == "interrupt":
                source = source.replace("task_timeout_s = 120", "task_timeout_s = 18")
            cfg.write_text(source)
            (root / ".env").write_text(
                "MODEL_API_KEY_ENV=LOCAL\nLOCAL=fixture-only\nMODEL_PROTOCOL=bigmodel\n"
                f"MODEL_NAME=glm-5.3-flash\nMODEL_BASE_URL=http://127.0.0.1:{server.server_port}/v1\n")
            server.requests, server.mode, server.stop = [], mode, Event()
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, NO_PROXY="127.0.0.1"):
                    options = {}
                    if mode == "long":
                        task_id = "build-cython-ext" if name == "pi" else "headless-terminal"
                        options = dict(task_config=TASK, task_id=task_id)
                    run = run_harness(cfg, root / "runs", **options)
            finally:
                server.stop.set()
                server.shutdown()
                thread.join()
            archive = RunArchive.open(root / "runs", run["reference"])
            archive.verify()
            instance = archive.path / "instances" / name
            debug = (instance / "native/stderr.log").read_text()[-1500:]
            result = run["result"]
            trace = result["coverage"]["trace"]
            if mode == "nonstream":
                self.assertTrue(1 <= len(server.requests) <= 4, debug)
            else:
                expected = {"long": 32, "retry": 5, "interrupt": 1, "exhaust": 4}
                self.assertEqual(len(server.requests), expected[mode], debug)
            for request in server.requests:
                self.assertIs(request["stream"], True)
                self.assertEqual(request.get("max_tokens", request.get("max_completion_tokens")), 128000)
                self.assertEqual(request["reasoning_effort"], "max")
                self.assertEqual(request["thinking"]["type"], "enabled")
            def rows(stream):
                return [json.loads(line) for line in (instance / f"trace/{stream}.jsonl").read_text().splitlines()]
            requests = rows("model-requests")
            events = [e for e in rows("events") if e["phase"] == "model_request"]
            self.assertEqual(len(requests), len(server.requests))
            if mode in ("exhaust", "nonstream"):
                self.assertEqual(result["execution_status"], "exited_error", debug)
                self.assertEqual(trace["tool_execution_count"], 0)
                self.assertTrue(all(e["status"] == "error" for e in events), events)
                self.assertEqual([r["attempt"] for r in requests], list(range(1, len(requests) + 1)))
                return
            self.assertEqual(requests[0]["first_content_event"], "thinking_delta", requests)
            self.assertGreaterEqual(requests[0]["last_content_ns"], requests[0]["first_content_ns"])
            if mode == "long":
                self.assertEqual(trace["tool_execution_count"], 31)
                self.assertEqual(trace["tool_snapshot_pairs"], 31)
                self.assertEqual(result["harness_exit_status"], "Completed", debug)
                self.assertEqual(result["submission_status"], "saved")
                self.assertEqual(archive._read_json("environment.json")["verified_network"], "bridge")
                for filename in ("app.tar", "site-packages.tar"):
                    self.assertGreater((archive.path / "submission" / filename).stat().st_size, 0)
            elif mode == "retry":
                self.assertEqual(result["validation_status"], "passed", debug)
                self.assertEqual([r["request_id"] for r in requests], ["1.1","2.1","2.2","2.3","2.4"])
                self.assertEqual([e["status"] for e in events], ["ok","error","error","error","ok"])
                self.assertEqual(trace["tool_execution_count"], 1)
                self.assertEqual(trace["model_turn_count"], 2)
                self.assertEqual(result["collection_status"], "complete", trace["issues"])
            else:
                self.assertEqual(result["execution_status"], "timeout", debug)
                self.assertEqual(result["collection_status"], "partial")
                self.assertEqual(trace["interrupted_model_requests"], 1)
                self.assertEqual(events[0]["status"], "interrupted")
                self.assertEqual(events[0]["end_mono_ns"], result["timing"]["end_mono_ns"])
                self.assertIsNone(events[0]["duration_ns"])
                self.assertEqual(requests[0]["stop_reason"], "timeout")

    @unittest.skipUnless(os.getenv("ART_TEST_TB21_DOCKER") == "1", "requires actual TB2.1 images")
    def test_beyond_thirty_steps(self):
        for name in ("pi", "openhands"):
            with self.subTest(name=name):
                self.run_case(name, "long")

    def test_retry_exhaustion(self):
        for name in ("pi", "openhands"):
            with self.subTest(name=name):
                self.run_case(name, "exhaust")

    def test_reject_non_streaming_response(self):
        for name in ("pi", "openhands"):
            with self.subTest(name=name):
                self.run_case(name, "nonstream")

    def test_recovery(self):
        for name in ("pi", "openhands"):
            with self.subTest(name=name):
                self.run_case(name, "retry")

    def test_interruption(self):
        for name in ("pi", "openhands"):
            with self.subTest(name=name):
                self.run_case(name, "interrupt")
