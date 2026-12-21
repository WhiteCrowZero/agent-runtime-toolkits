"""Routing, pricing and credential boundaries for the Edge gateway."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.remote import plan

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.edge.model import load_model


ROOT = Path(__file__).resolve().parents[1]
ENV = """# The selector has no provider-specific meaning.
MODEL_API_KEY_ENV=LAB_KEY
LAB_KEY='test-secret'
OPENAI_API_KEY=other-secret
MODEL_PROTOCOL=openai
MODEL_NAME=team/alias
"""


class ModelConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / ".env"

    @patch.dict("os.environ", {}, clear=True)
    def test_provider_env_precedence(self):
        (self.root / "pyproject.toml").touch()
        self.path.write_text(ENV)
        other = self.root / "custom.env"
        other.write_text(ENV.replace("test-secret", "custom"))
        with patch.object(plan, "PROJECT_ROOT", self.root):
            self.assertEqual(plan.resolve_provider({}, None)[1], "test-secret")
            self.assertEqual(plan.resolve_provider({}, other)[1], "custom")
            with patch.dict("os.environ", LAB_KEY="system"):
                self.assertEqual(plan.resolve_provider({}, None)[1], "system")
            with self.assertRaises(ConfigError):
                plan.resolve_provider({}, self.root / "missing")

    def load(self, extra):
        self.path.write_text(ENV + extra)
        return load_model(self.path)

    def test_example_defaults_to_official_endpoint(self):
        example = (ROOT / ".env.example").read_text()
        self.path.write_text(example + "\nexport BIGMODEL_API_KEY='local # key' # fixture\n")
        model, key = load_model(self.path)
        self.assertEqual(key, "local # key")
        self.assertEqual(model.base_url, "https://open.bigmodel.cn/api/paas/v4")

    def test_official_defaults_depend_on_protocol_only(self):
        for protocol, address in {
            "openai": "https://api.openai.com/v1",
            "deepseek": "https://api.deepseek.com/v1",
            "bigmodel": "https://open.bigmodel.cn/api/paas/v4",
        }.items():
            for suffix in ("", "MODEL_BASE_URL=\n"):
                with self.subTest(protocol=protocol, suffix=suffix):
                    model, key = self.load(f"MODEL_PROTOCOL={protocol}\n" + suffix)
                    self.assertEqual(model.base_url, address)
                    self.assertEqual(model.name, "team/alias")
                    self.assertEqual(key, "test-secret")

    def test_custom_endpoint_preserves_explicit_prefix(self):
        for url, expected in [
            ("https://gateway.example/", "https://gateway.example/v1"),
            ("https://gateway.example/v1/", "https://gateway.example/v1"),
            ("http://localhost:9999/proxy/v2", "http://localhost:9999/proxy/v2"),
        ]:
            with self.subTest(url=url):
                model, _ = self.load("MODEL_PROTOCOL=deepseek\nMODEL_BASE_URL=" + url)
                self.assertEqual(model.base_url, expected)

    def test_invalid_route_never_falls_back_or_discloses_credentials(self):
        for setting in ("MODEL_NAME=", "MODEL_PROTOCOL=other", "MODEL_API_KEY_ENV=ABSENT",
                        "MODEL_API_KEY_ENV=test-secret", "MODEL_BASE_URL=not-a-url",
                        "MODEL_BASE_URL=https://user:test-secret@gateway.example",
                        "MODEL_BASE_URL=https://gateway.example/v1?key=test-secret",
                        "MODEL_BASE_URL=https://gateway.example/v1/chat/completions",
                        "MODEL_BASE_URL=https://[invalid", "MODEL_BASE_URL=https://gateway.example:bad"):
            with self.subTest(setting=setting), self.assertRaises(ConfigError) as caught:
                self.load(setting)
            self.assertNotIn("test-secret", str(caught.exception))

    def test_custom_rates_and_fallback(self):
        self.assertEqual(self.load("")[0].price_source, "fallback_estimate")
        self.assertEqual(self.load("MODEL_NAME=glm-5.3-flash")[0].price_source, "estimate")
        prefix = "MODEL_INPUT_USD_PER_MILLION=0.25\n"
        model, _ = self.load(prefix + "MODEL_OUTPUT_USD_PER_MILLION=2")
        self.assertEqual(model.price_source, "env")
        self.assertEqual(model.token_prices, {"input_cost_per_token": 2.5e-7, "output_cost_per_token": 2e-6})
        for rate in ("", "0", "-1", "nan", "inf", "free"):
            with self.subTest(rate=rate), self.assertRaises(ConfigError):
                self.load(prefix + "MODEL_OUTPUT_USD_PER_MILLION=" + rate)
