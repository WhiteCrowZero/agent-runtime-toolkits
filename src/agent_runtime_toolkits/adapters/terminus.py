"""Launch one bounded Terminus-2 trial using the installed Harbor CLI."""

from pathlib import Path
import subprocess

from agent_runtime_toolkits.collectors.harbor_runtime import HarborObservation, run_observed_harbor
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.runtimes.docker import DockerError


HARBOR = ("uvx", "--offline", "--from", "harbor==0.28.0")


def run_terminus_trial(
    task_dir: Path, data_root: Path, job_id: str, env: dict[str, str], model: str,
    endpoint: str, *options: str,
) -> tuple[Path, int, HarborObservation]:
    task_dir = task_dir.resolve()
    root = data_root.resolve()
    jobs = root / "harbor-native"
    if not (task_dir / "task.toml").is_file() or not (task_dir / "instruction.md").is_file():
        raise ConfigError("Expected a Harbor task directory")
    try:
        exit_code, observation = run_observed_harbor(
            (*HARBOR, "harbor", "run", "-p", str(task_dir), "-o", str(jobs), "--job-name", job_id,
             "-a", "terminus-2", "-m", model, "-k", "1", "-n", "1", "-r", "0",
             "--ak", "max_turns=2", "--ak", "enable_summarize=false",
             "--ak", "record_terminal_session=false", "--ak", f"api_base={endpoint}",
             "--quiet", *options),
            env, root, job_id,
        )
    except (DockerError, OSError, subprocess.TimeoutExpired) as exc:
        raise ConfigError(f"Harbor execution failed. Check harbor-observation/{job_id}") from exc
    trials = list((jobs / job_id).glob("*/result.json"))
    if len(trials) != 1:
        raise ConfigError(f"Expected one Harbor trial. Check harbor-observation/{job_id}")
    return trials[0].parent, exit_code, observation
