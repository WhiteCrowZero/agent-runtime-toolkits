from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.harness_runner import _dotenv, _last_periodic_snapshot, _wait_for_sampler
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.config import load_harness_config
from agent_runtime_toolkits.runtimes.docker import DockerError, Image, start_sampler


ROOT = Path(__file__).resolve().parents[1]
MINI_CONFIG = ROOT / "configs/harnesses/mini-swe-agent.toml"


class HarnessIntegrationTests(unittest.TestCase):
    def test_project_config_maps_selector_to_provider_profile(self):
        config = load_harness_config(MINI_CONFIG)
        self.assertEqual(config.harness_id, "mini-swe-agent")
        self.assertEqual(config.model_profiles["BIGMODEL_API_KEY"].litellm_api_key_env, "BIGMODEL_API_KEY")
        self.assertEqual(config.model_profiles["BIGMODEL_API_KEY"].model_name, "bigmodel/glm-5.3-flash")

    def test_dotenv_keeps_selector_and_provider_secrets_as_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("# test\nMODEL_API_KEY_ENV=GLM_API_KEY\nGLM_API_KEY='test-secret'\n", encoding="utf-8")
            values = _dotenv(path)
        self.assertEqual(values["MODEL_API_KEY_ENV"], "GLM_API_KEY")
        self.assertEqual(values["GLM_API_KEY"], "test-secret")

    def test_mini_overlay_renders_string_args_and_empty_forward_env(self):
        config = load_harness_config(MINI_CONFIG)
        adapter = get_adapter(config.harness_id)
        rendered = adapter.render_config(
            config.agent_config, workspace=Path("/tmp/task workspace"), runtime_dir=Path("/tmp/runtime"),
            run_id="run-test", config=config,
        )
        self.assertIn('image: "python:3.12-slim"', rendered)
        self.assertIn('output_path: "/tmp/runtime/trajectory.json"', rendered)
        self.assertIn('- "100000"', rendered)
        self.assertIn('- "type=bind,source=/tmp/task workspace,target=/workspace"', rendered)
        self.assertIn("forward_env: []", rendered)
        self.assertNotIn("__", rendered)

    def test_command_uses_upstream_default_and_project_overlay(self):
        config = load_harness_config(MINI_CONFIG)
        adapter = get_adapter(config.harness_id)
        source = HarnessSource(config.source_path, "2.4.6", config.source_path / "src/minisweagent/config/mini.yaml")
        command = adapter.build_command(
            source, task="test", model=config.model_profiles["BIGMODEL_API_KEY"].model_name,
            config_path=Path("/tmp/mini-swe-agent.yaml"), cost_limit=config.model_cost_limit,
        )
        self.assertIn(str(source.default_config), command)
        self.assertIn("minisweagent.run.mini", command[command.index("-c") + 1])
        self.assertIn("/tmp/mini-swe-agent.yaml", command)
        self.assertIn("--exit-immediately", command)
        self.assertIn("/tmp/trajectory.json", command)
        self.assertEqual(
            command[command.index("--environment-class") + 1],
            "agent_runtime_toolkits.harnesses.mini_swe_environment.ObservedDockerEnvironment",
        )
        self.assertIn('environment.collection_ready_file="/tmp/collection-ready"', command)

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
            "agent_runtime_toolkits.harness_runner.container_state", return_value={"Running": False},
        ), patch("agent_runtime_toolkits.harness_runner.docker", return_value="PermissionError") as docker:
            with self.assertRaisesRegex(DockerError, "sampler-ready: PermissionError"):
                _wait_for_sampler("b" * 64, Path(directory) / "sampler-ready")
            self.assertTrue(docker.call_args.kwargs["include_stderr"])

    def test_last_periodic_snapshot_skips_unavailable_counters_and_incomplete_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "samples.raw.jsonl"
            raw.write_text(
                '{"t_mono_ns": 1, "files": {"cpu.stat": {"availability": "ok"}}}\n'
                '{"t_mono_ns": 2, "files": {"cpu.stat": {"availability": "unsupported"}}}\n'
                '{"t_mono_ns": ',
                encoding="utf-8",
            )
            self.assertEqual(_last_periodic_snapshot(raw)["t_mono_ns"], 1)


if __name__ == "__main__":
    unittest.main()
