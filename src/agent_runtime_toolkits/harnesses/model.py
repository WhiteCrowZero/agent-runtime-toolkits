"""Shared Chat Completions configuration for host-side Harnesses."""

from dataclasses import dataclass
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from agent_runtime_toolkits.config import ConfigError


_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_OFFICIAL = {
    "openai": "https://api.openai.com/v1",
    "bigmodel": "https://open.bigmodel.cn/api/paas/v4",
    "deepseek": "https://api.deepseek.com/v1",
}

# https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5.3-flash.md
GLM_CONTEXT = 1_000_000
GLM_OUTPUT = 128_000
GLM_OPTIONS = {"thinking": {"type": "enabled", "clear_thinking": False},
               "reasoning_effort": "max", "tool_stream": True}
MAX_RETRIES = 3

# Budget estimates in USD per million tokens. Gateway prices can differ.
_RATES = {
    "glm-5.3-flash": (0.114286, 0.4),
    "deepseek-flash": (0.3, 1.2),
    "gpt-4o": (2.5, 10.0),
}


@dataclass(frozen=True, slots=True)
class ModelConfig:
    name: str
    protocol: str
    base_url: str
    input_per_million: float
    output_per_million: float
    price_source: str

    @property
    def glm_flash(self) -> bool:
        return self.protocol == "bigmodel" and self.name.lower() in {"glm-5.3-flash", "glm-5.3-flashx"}

    @property
    def token_prices(self) -> dict[str, float]:
        return {"input_cost_per_token": self.input_per_million / 1e6,
                "output_cost_per_token": self.output_per_million / 1e6}


def _dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        raise ConfigError(f"Project .env is not readable at {path}: {exc}") from exc
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, equal, value = line.partition("=")
        name = name.strip()
        if not equal or not _ENV_NAME.fullmatch(name):
            raise ConfigError(f"Invalid .env assignment on line {number}")
        raw_value = value.strip()
        if raw_value.startswith(("'", '"')):
            quoted, closing, tail = raw_value[1:].partition(raw_value[0])
            if not closing or (tail.strip() and not tail.lstrip().startswith("#")):
                raise ConfigError(f"Invalid quoted .env value on line {number}")
            values[name] = quoted
        else:
            values[name] = re.split(r"\s+#", value, maxsplit=1)[0].strip()
    return values


def _endpoint(url: str, protocol: str) -> str:
    if not url:
        return _OFFICIAL[protocol]
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.port != 0
                 and parsed.username is None and not any(c.isspace() or c in "?#\\" for c in url))
    except ValueError:
        valid = False
    if not valid or parsed.path.rstrip("/").endswith("/chat/completions"):
        raise ConfigError("MODEL_BASE_URL must be an HTTP(S) API base without credentials, query or fragment")
    return url.rstrip("/") + ("" if parsed.path.strip("/") else "/v1")


def _rates(values: dict[str, str], name: str) -> tuple[float, float, str]:
    fields = ("MODEL_INPUT_USD_PER_MILLION", "MODEL_OUTPUT_USD_PER_MILLION")
    if not any(values.get(k) for k in fields):
        if name in _RATES:
            return *_RATES[name], "estimate"
        return *_RATES["gpt-4o"], "fallback_estimate"
    try:
        rates = [float(values.get(k, "")) for k in fields]
        if not all(math.isfinite(rate) and rate > 0 for rate in rates):
            raise ValueError
    except ValueError:
        raise ConfigError(f"{fields[0]} and {fields[1]} must both be positive finite numbers") from None
    return rates[0], rates[1], "env"


def load_model(path: Path, *, offline=False) -> tuple[ModelConfig, str]:
    """Return public routing/price metadata separately from the selected secret."""
    values = _dotenv(path)
    selector = values.get("MODEL_API_KEY_ENV", "").strip()
    if not _ENV_NAME.fullmatch(selector):
        raise ConfigError("MODEL_API_KEY_ENV must name a key variable in project .env")
    secret = values.get(selector, "").strip()
    if offline and not secret:
        secret = "offline-no-api-credential"
    if not secret:
        raise ConfigError("Selected key variable is empty in project .env")
    name = values.get("MODEL_NAME", "").strip()
    if not name or name.startswith("-") or any(c.isspace() for c in name):
        raise ConfigError("MODEL_NAME must be the model ID accepted by the endpoint")
    protocol = values.get("MODEL_PROTOCOL", "").strip().lower()
    if protocol not in _OFFICIAL:
        raise ConfigError("MODEL_PROTOCOL must be one of: " + ", ".join(_OFFICIAL))
    url = _endpoint(values.get("MODEL_BASE_URL", "").strip(), protocol)
    if secret in (name, url) or (len(secret) >= 8 and (secret in name or secret in url)):
        raise ConfigError("Keep credentials out of MODEL_NAME and MODEL_BASE_URL")
    return ModelConfig(name, protocol, url, *_rates(values, name)), secret
