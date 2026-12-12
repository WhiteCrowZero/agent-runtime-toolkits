"""External Harness adapters used by the shared experiment runner."""

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.mini_swe_agent import MiniSweAgentAdapter
from agent_runtime_toolkits.harnesses.openhands_adapter import OpenHandsAdapter
from agent_runtime_toolkits.harnesses.pi import PiAdapter

ADAPTERS = {"mini-swe-agent": MiniSweAgentAdapter(), "pi": PiAdapter(), "openhands": OpenHandsAdapter()}


def get_adapter(harness_id: str):
    try:
        return ADAPTERS[harness_id]
    except KeyError as exc:
        available = ", ".join(sorted(ADAPTERS))
        raise ConfigError(f"Unknown harness {harness_id!r}; registered harnesses: {available}") from exc
