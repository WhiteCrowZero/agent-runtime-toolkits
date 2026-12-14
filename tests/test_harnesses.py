import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.collectors.harness_session import _last_periodic_line, _wait_for_sampler
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.config import load_harness_config
from agent_runtime_toolkits.harnesses.model import ModelConfig
from agent_runtime_toolkits.runtimes.docker import DockerError, Image, start_sampler


ROOT = Path(__file__).resolve().parents[1]
MODEL = ModelConfig("team/alias", "openai", "https://gateway.example/v1", 1, 2, "env")
MINI_CONFIG = ROOT / "configs/harnesses/mini-swe-agent.toml"


class HarnessIntegrationTests(unittest.TestCase):
    def test_mini_overlay_renders_string_args_and_empty_forward_env(self):
        config = load_harness_config(MINI_CONFIG)
        adapter = get_adapter(config.harness_id)
        rendered = adapter.render_config(
            MODEL, workspace=Path("/tmp/task workspace"), runtime_dir=Path("/tmp/runtime"),
            run_id="run-test", config=config,
        )
        settings = json.loads(rendered)
        self.assertEqual(settings["model"]["model_kwargs"]["api_base"], MODEL.base_url)
        self.assertEqual(settings["model"]["token_prices"], MODEL.token_prices)
        self.assertEqual(settings["agent"]["output_path"], "/tmp/runtime/trajectory.json")
        self.assertEqual(settings["agent"]["step_limit"], config.model_step_limit)
        self.assertEqual(settings["agent"]["cost_limit"], config.model_cost_limit)
        env = settings["environment"]
        self.assertEqual(env["image"], "python:3.12-slim")
        self.assertEqual(env["forward_env"], [])
        self.assertEqual(env["environment_class"],
                         "agent_runtime_toolkits.harnesses.mini_swe_environment.ObservedDockerEnvironment")
        self.assertEqual(env["collection_ready_file"], "/tmp/runtime/collection-ready")
        args = env["run_args"]
        self.assertTrue(all(isinstance(arg, str) for arg in args))
        self.assertIn("--network=none", args)
        self.assertIn("--pull=never", args)
        self.assertIn("agent-runtime-toolkits.run=run-test", args)
        self.assertEqual(args[args.index("--cpu-quota") + 1], "100000")
        self.assertEqual(args[args.index("--mount") + 1], "type=bind,source=/tmp/task workspace,target=/workspace")

    def test_command_uses_upstream_default_and_project_overlay(self):
        config = load_harness_config(MINI_CONFIG)
        adapter = get_adapter(config.harness_id)
        source = HarnessSource(config.source_path, "2.4.6", config.source_path / "src/minisweagent/config/mini.yaml")
        command = adapter.build_command(
            source, task="test", model=MODEL.name,
            config_path=Path("/tmp/agent-config.yaml"), cost_limit=config.model_cost_limit,
        )
        self.assertEqual(command[command.index("--model") + 1], "openai/team/alias")
        self.assertEqual([command[i + 1] for i, arg in enumerate(command) if arg == "--config"],
                         [str(source.default_config), "/tmp/agent-config.yaml"])
        self.assertIn("minisweagent.run.mini", command[command.index("-c") + 1])
        self.assertIn("--exit-immediately", command)
        self.assertIn("/tmp/trajectory.json", command)

    def test_sampler_uses_control_directory_owner_without_capabilities(self):
        image = Image("sha256:" + "a" * 64, "linux", "amd64", ())
        with tempfile.TemporaryDirectory() as directory, patch(
            "agent_runtime_toolkits.runtimes.docker.docker", return_value="b" * 64,
        ) as docker:
            owner = Path(directory).stat()
            start_sampler(image, "c" * 64, 17, directory, 200, 20, "test")
            args = docker.call_args.args
            self.assertEqual(args[args.index("--user") + 1], f"{owner.st_uid}:{owner.st_gid}")
            self.assertEqual(args[args.index("--cap-drop") + 1], "ALL")

    def test_waiting_for_dead_sampler_surfaces_its_logs(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "agent_runtime_toolkits.collectors.harness_session.container_state", return_value={"Running": False},
        ), patch("agent_runtime_toolkits.collectors.harness_session.docker", return_value="PermissionError") as docker:
            with self.assertRaisesRegex(DockerError, "sampler-ready: PermissionError"):
                _wait_for_sampler("b" * 64, Path(directory) / "sampler-ready")
            self.assertTrue(docker.call_args.kwargs["include_stderr"])

    def test_last_periodic_line_skips_unavailable_counters_and_incomplete_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "samples.raw.jsonl"
            raw.write_text(
                '{"t_mono_ns": 1, "files": {"cpu.stat": {"availability": "ok"}}}\n'
                '{"t_mono_ns": 2, "files": {"cpu.stat": {"availability": "unsupported"}}}\n'
                '{"t_mono_ns": ',
                encoding="utf-8",
            )
            self.assertEqual(_last_periodic_line(raw), 1)


if __name__ == "__main__":
    unittest.main()
