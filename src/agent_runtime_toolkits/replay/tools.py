"""Replay a trusted, complete serial tool trace in a fresh, unmounted task image."""

import json
import re
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError, Resources
from agent_runtime_toolkits.harnesses.base import HarnessSource
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.harnesses.docker_task import docker_task
from agent_runtime_toolkits.replay.steps import eligibility
from agent_runtime_toolkits.tasks import WORKLOADS, Task


class ToolAdapter:
    """Use the normal release, sampler, timeout, submission and cleanup paths."""

    harness_id = "tool-worker"
    task_container_role = "tool-replay-task"
    config_suffix = ".json"
    streaming = observes_model = False
    observes_tools = True
    capabilities = frozenset({"docker", "exec"})

    def __init__(self, source, payload, count):
        self.source = source
        self.payload = payload
        self.count = count

    def inspect_source(self, path):
        return HarnessSource(path, "1", Path(__file__))

    def render_config(self, model, *, workspace, runtime_dir, run_id, config, container_cwd):
        task = docker_task(config, workspace, runtime_dir, run_id, self.task_container_role, container_cwd)
        (runtime_dir / "actions.jsonl").write_bytes(self.payload)
        return json.dumps(dict(task, source=self.source.reference, expected_calls=self.count))

    def build_environment(self, *, base_env, **kwargs):
        return {
            "PATH": base_env["PATH"],
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def build_command(self, source, *, config_path, **kwargs):
        return (sys.executable, "-P", "-m", "agent_runtime_toolkits.replay.tool_worker", str(config_path))

    def native_artifacts(self, workspace, runtime_dir):
        return {"tool-receipt.json": runtime_dir / "tool-receipt.json"}

    def exit_status(self, native):
        path = native / "tool-receipt.json"
        return json.loads(path.read_bytes())["status"] if path.is_file() else "incomplete"

    def check_result(self, archive, native, validation):
        status = self.exit_status(native)
        if status != "matched":
            return status
        if "dataset" not in self.source._read_json("inputs.json"):
            return "matched" if validation == "passed" else "submission_mismatch"
        expected = self.source._manifest().get("submission_sha256", {})
        files = archive.path / "submission"
        actual = archive._submission_hashes(
            {p.relative_to(archive.path).as_posix() for p in files.rglob("*") if p.is_file()}
        )
        return "matched" if expected == actual else "submission_mismatch"


def prepare(source, root):
    source.verify()
    manifest = source._manifest()
    result = source._read_json("result.json")
    cfg = source._read_json("config.resolved.json")
    inputs = source._read_json("inputs.json")
    if (
        manifest.get("harness_layout_version") != 4
        or result["execution_status"] != "completed"
        or result["collection_status"] != "complete"
        or cfg.get("tool_source")
        or cfg["collection_profile"] not in ("standard", "diagnostic")
        or not cfg["observe_plugin"]
        or result["coverage"]["trace"].get("tool_replay", {}).get("eligible") is not True
    ):
        raise ConfigError("Expected a complete, replayable standard or diagnostic Harness run")
    image = source._read_json("environment.json")["local_image"]["id"]
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ConfigError("Missing immutable environment image")
    prefix = "instances/" + cfg["harness_id"] + "/trace/"
    hashes = manifest["evidence_sha256"]
    for path in (
        "inputs.json",
        "config.resolved.json",
        "environment.json",
        "result.json",
        prefix + "events.jsonl",
        prefix + "tool-calls.jsonl",
    ):
        if path not in hashes:
            raise ConfigError("Unverified replay inputs")
    payload = source._file(prefix + "tool-calls.jsonl").read_bytes()
    if sha256(payload).hexdigest() != hashes[prefix + "tool-calls.jsonl"]:
        raise ConfigError("Changed tool trace")
    calls = list(map(json.loads, payload.splitlines()))
    with source._file(prefix + "events.jsonl").open("rb") as stream:
        events = []
        docker_ids = set()
        for event in map(json.loads, stream):
            if event["phase"] == "tool_execute":
                events.append(event)
            elif event["phase"] == "docker_exec":
                docker_ids.add(event["event_id"])
    linked = [key for c in calls for key in c.get("docker_exec_ids", [c.get("docker_exec_id")])]
    if len(linked) != len(docker_ids) or set(linked) != docker_ids:
        raise ConfigError("Unaccounted Docker execution")
    if eligibility(calls, events) or [e["event_id"] for e in events] != [c["event_id"] for c in calls]:
        raise ConfigError("Incomplete or ambiguous tool trace")
    files = {}
    save = None
    if dataset := inputs.get("dataset"):
        if (
            dataset not in WORKLOADS
            or result.get("submission_status") != "saved"
            or not manifest.get("submission_sha256")
            or not cfg.get("container_cwd", "").startswith("/")
        ):
            raise ConfigError("Missing supported task environment or reference submission")
        save = WORKLOADS[dataset].save_submission
        for name, digest in inputs["sha256"].items():
            if hashes.get("task/" + name) != digest:
                raise ConfigError("Unverified task file")
            data = source._file("task/" + name).read_bytes()
            if sha256(data).hexdigest() != digest:
                raise ConfigError("Changed task file")
            files[name] = data
    elif (
        cfg["capabilities"]["initial_state"] != "empty_workspace"
        or not inputs.get("expected_file")
        or result["validation_status"] != "passed"
    ):
        raise ConfigError("Workspace replay requires a validated expected file")
    if not dataset and (
        Path(inputs["expected_file"]).is_absolute()
        or ".." in Path(inputs["expected_file"]).parts
        or not isinstance(inputs.get("expected_content"), str)
        or cfg.get("container_cwd")
    ):
        raise ConfigError("Invalid expected workspace file")
    if any(type(cfg[k]) is not int or cfg[k] < 1 for k in ("task_timeout_s", "collection_interval_ms")):
        raise ConfigError("Invalid replay timing")
    raw = cfg["resources"]
    if any(type(v) is not int or v < (0 if k == "swap_mib" else 1) for k, v in raw.items()):
        raise ConfigError("Invalid resource limits")
    config = HarnessConfig(
        path=root / "configs/harnesses/tool-worker.toml",
        experiment_id="tool-replay",
        harness_id="tool-worker",
        source_path=root,
        workspace_root=root / "workspaces",
        environment_image=image,
        task_timeout_s=cfg["task_timeout_s"],
        collection_interval_ms=cfg["collection_interval_ms"],
        model_cost_limit=0,
        model_step_limit=0,
        resources=Resources(**raw),
        smoke={},
        collection_profile=cfg["collection_profile"],
    )
    return (
        Task(
            config,
            "",
            inputs,
            smoke=cfg["smoke"],
            container_cwd=cfg.get("container_cwd"),
            files=files,
            save_submission=save,
        ),
        ToolAdapter(source, payload, len(calls)),
    )


def replay_tools(data_root, reference):
    from agent_runtime_toolkits.executor import Attempt

    source = RunArchive.open(data_root, reference)
    with TemporaryDirectory(prefix="art-tools-") as tmp:
        try:
            task, adapter = prepare(source, Path(tmp))
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ConfigError(f"Cannot replay tools: {exc}") from exc
        return Attempt(task, data_root, None, None, None, tools=adapter).run()
