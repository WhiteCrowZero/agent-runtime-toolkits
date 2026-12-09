from pathlib import Path
import tempfile
import unittest

from agent_runtime_toolkits.harness_runner import _dotenv
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.config import load_harness_config


ROOT = Path(__file__).resolve().parents[1]


class HarnessIntegrationTests(unittest.TestCase):
    def test_project_config_maps_selector_to_provider_profile(self):
        config = load_harness_config(ROOT / "configs/harnesses/mini-swe-agent.toml")
        self.assertEqual(config.harness_id, "mini-swe-agent")
        self.assertEqual(config.model_profiles["GLM_API_KEY"].litellm_api_key_env, "BIGMODEL_API_KEY")
        self.assertEqual(config.model_profiles["GLM_API_KEY"].model_name, "bigmodel/glm-5.3-flash")

    def test_dotenv_keeps_selector_and_provider_secrets_as_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("# test\nMODEL_API_KEY_ENV=GLM_API_KEY\nGLM_API_KEY='test-secret'\n", encoding="utf-8")
            values = _dotenv(path)
        self.assertEqual(values["MODEL_API_KEY_ENV"], "GLM_API_KEY")
        self.assertEqual(values["GLM_API_KEY"], "test-secret")

    def test_mini_overlay_renders_string_args_and_empty_forward_env(self):
        config = load_harness_config(ROOT / "configs/harnesses/mini-swe-agent.toml")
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
        config = load_harness_config(ROOT / "configs/harnesses/mini-swe-agent.toml")
        adapter = get_adapter(config.harness_id)
        source = adapter.inspect_source(config.source_path)
        command = adapter.build_command(
            source, task="test", model=config.model_profiles["GLM_API_KEY"].model_name,
            config_path=Path("/tmp/mini.yaml"), cost_limit=config.model_cost_limit,
        )
        self.assertIn(str(source.default_config), command)
        self.assertIn("/tmp/mini.yaml", command)
        self.assertIn("--exit-immediately", command)
        self.assertIn("/tmp/mini.yaml", command)
        self.assertIn("/tmp/trajectory.json", command)


if __name__ == "__main__":
    unittest.main()
