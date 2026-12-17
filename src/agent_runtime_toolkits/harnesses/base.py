"""Adapter contract for plugging an external Harness into the shared runner."""
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.harnesses.model import ModelConfig


COLLECTION_READY_FILE = "collection-ready"


@dataclass(frozen=True, slots=True)
class HarnessSource:
    path: Path
    version: str
    default_config: Path


class HarnessAdapter(Protocol):
    harness_id: str
    config_suffix: str
    task_container_role: str
    capabilities: frozenset[str]
    streaming: bool
    observes_model: bool
    observes_tools: bool

    def inspect_source(self, path: Path) -> HarnessSource: ...
    def render_config(self, model: ModelConfig, *, workspace: Path, runtime_dir: Path, run_id: str,
                      config: HarnessConfig, container_cwd: str | None = None) -> str: ...
    def build_command(self, source: HarnessSource, *, task: str, model: str,
                      config_path: Path, cost_limit: float | None) -> tuple[str, ...]: ...
    def build_environment(self, *, base_env: dict[str, str], runtime_dir: Path,
                          config_path: Path, model_name: str, api_key: str) -> dict[str, str]: ...
    def exit_status(self, native: Path) -> str | None: ...
    def native_artifacts(self, workspace: Path, runtime_dir: Path) -> dict[str, Path]: ...
