"""Optional loopback integration of the external Mini checkout, Docker and the sampler."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import gzip
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.harness_runner import run_harness
from agent_runtime_toolkits.runtimes.docker import DockerError
from agent_runtime_toolkits.harnesses.mini_swe_agent import MiniSweAgentAdapter


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT.parent / "harnesses/mini-swe-agent"
CONFIG = ROOT / "configs/harnesses/mini-swe-agent.toml"


class Fixture(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.routes.append((self.path, body["model"], self.headers.get("Authorization")))
        messages = body["messages"]
        step = sum(m["role"] == "assistant" for m in messages)
        commands = [
            ["exit 7", "printf '%s' OK > RESULT.txt"],
            ["python -c 'print(12000 * chr(97))'"],
            ["echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"],
        ][step]
        calls = [{"id": f"call-{step}-{i}", "type": "function",
                  "function": {"name": "bash", "arguments": json.dumps({"command": cmd})}}
                 for i, cmd in enumerate(commands)]
        response = {
            "object": "chat.completion", "id": f"response-{step}", "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "tool_calls",
                         "message": {"role": "assistant", "content": None, "tool_calls": calls}}],
            "usage": {"prompt_tokens": 100 + step, "completion_tokens": 20, "total_tokens": 120 + step,
                      "prompt_tokens_details": {"cached_tokens": 2}},
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())


@unittest.skipUnless(os.getenv("ART_TEST_MINI_DOCKER") == "1", "requires Docker and the locked Mini checkout")
class RealHarnessTests(unittest.TestCase):
    @contextmanager
    def fixture(self):
        with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Fixture) as server:
            root = Path(tmp)
            cfg = root / "configs/harnesses/mini-swe-agent.toml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(CONFIG.read_text().replace("../../../harnesses/mini-swe-agent", str(SOURCE)))
            (root / ".env").write_text(
                "MODEL_API_KEY_ENV=MY_KEY\nMY_KEY=fake-local-fixture-key\nMODEL_PROTOCOL=openai\n"
                f"MODEL_NAME=team/alias\nMODEL_BASE_URL=http://127.0.0.1:{server.server_port}/v1\n")
            server.routes = []
            build = MiniSweAgentAdapter.build_environment

            def offline(self, **kwargs):
                return {**build(self, **kwargs), "UV_OFFLINE": "1", "LITELLM_LOCAL_MODEL_COST_MAP": "True",
                        "MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": "1", "NO_PROXY": "127.0.0.1"}

            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(MiniSweAgentAdapter, "build_environment", offline):
                    run = run_harness(cfg, root / "runs")
            finally:
                server.shutdown()
                thread.join()
            archive = RunArchive.open(root / "runs", run["reference"])
            archive.verify()
            instance = archive.path / "instances/mini-swe-agent"
            result = run["result"]
            self.assertEqual(result["validation_status"], "passed",
                             (result, (instance / "native/stderr.log").read_text()[-1500:]))
            self.assertEqual(server.routes, [("/v1/chat/completions", "team/alias", "Bearer fake-local-fixture-key")] * 3)
            yield root, archive, instance, result

    def test_missing_terminal_references_periodic_data(self):
        with patch("agent_runtime_toolkits.collectors.harness_session.read_namespace", side_effect=DockerError("lost terminal")):
            with self.fixture() as (root, archive, instance, result):
                self.assertEqual(result["collection_status"], "partial")
                coverage = result["coverage"]
                self.assertEqual(coverage["cgroup_end_source"], "last_periodic_sample")
                resources = instance / "resources"
                lines = gzip.decompress((resources / "container-samples.jsonl.gz").read_bytes()).decode().splitlines()
                self.assertEqual(coverage["cgroup_end_line"], len(lines))
                self.assertFalse((resources / "cgroup-end.json").exists())
                self.assertTrue((root / ".runtime/harnesses/mini-swe-agent" / archive.run_id / "observer.jsonl").is_file())

    def test_missing_sampler_keeps_independent_baseline(self):
        with patch("agent_runtime_toolkits.collectors.harness_session.start_sampler", side_effect=DockerError("no sampler")):
            with self.fixture() as (_, _, instance, result):
                self.assertEqual(result["collection_status"], "partial")
                self.assertEqual(result["coverage"]["cgroup_start_source"], "on_demand")
                self.assertIsNone(result["coverage"]["cgroup_start_line"])
                resources = instance / "resources"
                self.assertFalse((resources / "container-samples.jsonl").exists())
                baseline = json.loads((resources / "cgroup-start.json").read_text())
                self.assertIn("cpu.stat", baseline["files"])
                self.assertNotIn("memory.max", baseline["files"])
                self.assertIn("memory.max", json.loads((resources / "container.json").read_text())["limits"])

    def test_loopback(self):
        with self.fixture() as (root, archive, instance, result):
            self.assertEqual(result["collection_status"], "complete", result)
            coverage = result["coverage"]["trace"]
            self.assertEqual(coverage["tool_snapshot_pairs"], 4)
            self.assertEqual(coverage["docker_exec_matched"], 4, coverage)
            self.assertGreater(coverage["host_full_memory_observations"], 0)

            def rows(name):
                return [json.loads(line) for line in (instance / f"trace/{name}.jsonl").read_text().splitlines()]

            tools = rows("tool-calls")
            events = {r["event_id"]: r for r in rows("events")}
            self.assertEqual([events[c["event_id"]]["status"] for c in tools], ["error", "ok", "ok", "submitted"])
            self.assertEqual([events[c["docker_exec_id"]]["returncode"] for c in tools], [7, 0, 0, 0])
            self.assertEqual(tools[-1]["observation_returncode"], -1)
            self.assertEqual(tools[2]["elided_chars"], 2001)
            self.assertEqual(tools[2]["elided_bytes"], 2001)
            self.assertEqual([c["turn_id"] for c in tools], [1, 1, 2, 3])
            for tool in tools:
                self.assertIn("periodic_sample_lines", tool)
                execute = events[tool["event_id"]]
                dispatch = events[tool["dispatch_event_id"]]
                docker = events[tool["docker_exec_id"]]
                self.assertEqual(execute["parent_event_id"], tool["dispatch_event_id"])
                self.assertEqual(dispatch["phase"], "tool_dispatch")
                self.assertGreaterEqual(dispatch["duration_ns"], execute["duration_ns"])
                self.assertGreaterEqual(execute["duration_ns"], docker["duration_ns"])
                self.assertTrue({"before_wait_ns", "after_wait_ns", "command_bytes"} <= tool.keys())
                self.assertFalse({"status", "duration_ns", "dispatch_duration_ns", "docker_duration_ns",
                                  "docker_returncode", "origin_t"} & tool.keys())
            for event in events.values():
                self.assertFalse({"before_snapshot_id", "after_snapshot_id", "command_bytes", "combined_output_bytes",
                                  "observations", "context_bytes", "prompt_tokens", "before_wait_ns"} & event.keys())
            self.assertGreater(rows("context-snapshots")[1]["trajectory_bytes_at_request"], 0)
            self.assertGreater(rows("context-snapshots")[1]["message_bytes_by_role"]["tool"], 0)
            self.assertEqual([r["prompt_tokens"] for r in rows("model-requests")], [100, 101, 102])
            self.assertEqual([r["cached_tokens"] for r in rows("model-requests")], [2, 2, 2])
            self.assertEqual({item.name for item in instance.iterdir()}, {"native", "trace", "resources"})
            self.assertTrue((instance / "native/trajectory.json").is_file())
            runtime = root / ".runtime/harnesses/mini-swe-agent" / archive.run_id
            for name in ("trajectory.json", "runner.jsonl", "observer.jsonl", "agent-config.yaml", "collection-ready"):
                self.assertFalse((runtime / name).exists(), name)
            config = json.loads((archive.path / "config.resolved.json").read_text())
            self.assertEqual(config["agent_config"], "instances/mini-swe-agent/native/agent-config.resolved.yaml")
            settings = json.loads((archive.path / config["agent_config"]).read_bytes())
            self.assertEqual(settings["model"]["model_kwargs"]["api_base"], config["model"]["base_url"])
            self.assertIn(f"agent-runtime-toolkits.run={archive.run_id}", settings["environment"]["run_args"])
            self.assertEqual(len(gzip.decompress((instance / "resources/host-samples.jsonl.gz").read_bytes()).decode().splitlines()),
                             coverage["host_sample_count"])
            samples = gzip.decompress((instance / "resources/container-samples.jsonl.gz").read_bytes()).decode().splitlines()
            resources = instance / "resources"
            receipt = json.loads((resources / "sampler-receipt.json").read_text())
            self.assertEqual(len(samples), receipt["samples"])
            self.assertEqual(receipt["stop_reason"], "stop_requested")
            self.assertFalse({"sample_count", "sampler_stop_reason", "sample_interval_ms"} & result["coverage"].keys())
            self.assertNotIn("summary", result)
            self.assertNotIn("coverage", archive.inspect()["manifest"])
            self.assertFalse((resources / "cgroup-start.json").exists())
            self.assertEqual(result["coverage"]["cgroup_start_source"], "first_periodic_sample")
            self.assertEqual(result["coverage"]["cgroup_start_line"], 1)
            self.assertEqual(result["coverage"]["cgroup_end_source"], "on_demand")
            metadata = json.loads((resources / "container.json").read_text())
            limits = {"cpu.max", "memory.max", "memory.swap.max", "pids.max"}
            self.assertEqual(set(metadata["limits"]), limits)
            self.assertIn(metadata["container_id"], metadata["group"])
            self.assertEqual(int(metadata["limits"]["memory.max"]["text"]), config["resources"]["memory_mib"] * 2**20)
            def check_dynamic(sample):
                self.assertFalse({"pid", "group", "limits"} & sample.keys())
                self.assertFalse(limits & sample["files"].keys())
                self.assertIn("memory.current", sample["files"])
            check_dynamic(json.loads((resources / "cgroup-end.json").read_text()))
            for row in map(json.loads, samples):
                check_dynamic(row)
                self.assertNotIn("collector_group", row)
            self.assertTrue(all(1 <= n <= len(samples) for tool in tools for n in tool["periodic_sample_lines"]))
            self.assertTrue(all("before" not in row and "after" not in row for row in events.values()))
            self.assertEqual(archive.inspect()["manifest"]["harness_layout_version"], 4)
            snapshots = {r["snapshot_id"]: r for r in map(json.loads, gzip.decompress((
                instance / "resources/tool-snapshots.jsonl.gz").read_bytes()).decode().splitlines())}
            self.assertEqual(len(snapshots), 8)
            for call in tools:
                pair = [snapshots[call[f"{side}_snapshot_id"]] for side in ("before", "after")]
                self.assertEqual([r["boundary"] for r in pair], ["before", "after"])
                self.assertTrue(all(r["tool_event_id"] == call["event_id"] for r in pair))
                before, after = [r["snapshot"] for r in pair]
                check_dynamic(before)
                check_dynamic(after)
                self.assertLess(before["t_mono_ns"], after["t_mono_ns"])
            for name in archive.inspect()["manifest"]["artifacts"]:
                self.assertNotIn(b"fake-local-fixture-key", (archive.path / name).read_bytes())
