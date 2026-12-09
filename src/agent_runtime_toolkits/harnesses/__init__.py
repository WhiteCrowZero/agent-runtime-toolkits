"""External Harness adapters used by the shared experiment runner."""

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.mini_swe_agent import MiniSweAgentAdapter

ADAPTERS = {"mini-swe-agent": MiniSweAgentAdapter()}


def get_adapter(harness_id: str):
    try:
        return ADAPTERS[harness_id]
    except KeyError as exc:
        available = ", ".join(sorted(ADAPTERS))
        raise ConfigError(f"Unknown harness {harness_id!r}; registered harnesses: {available}") from exc
