"""Use the pinned AgentSysPerf proxy for a small recorded Ollama trial."""

from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
from typing import Any
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from agent_runtime_toolkits.adapters.harbor import HarborReplayEvidence, import_harbor
from agent_runtime_toolkits.adapters.terminus import HARBOR, run_terminus_trial
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError, validate_id


COMMIT = "3f3219036b7d77e4897adcd68596edfb20a3ab94"
OLLAMA = "http://127.0.0.1:11434"
MODEL = "qwen3:0.6b"
FIXTURE = "replay/fixture.jsonl"
TASK_FILES = ("instruction.md", "task.toml", "environment/Dockerfile", "environment/docker-compose.yaml", "tests/test.sh")
OUTPUT_LIMIT = 192


def _get_json(url: str, timeout: float = 1) -> dict[str, Any]:
    with build_opener(ProxyHandler({})).open(url, timeout=timeout) as response:
        return json.load(response)


def _recording_model(name: str = MODEL) -> dict[str, Any]:
    try:
        version = _get_json(f"{OLLAMA}/api/version")["version"]
        model = next(row for row in _get_json(f"{OLLAMA}/api/tags")["models"] if row["name"] == name)
    except (URLError, TimeoutError, KeyError, StopIteration) as exc:
        raise ConfigError(f"Ollama and {name} must be available on the WSL loopback") from exc
    return {"name": name, "ollama_version": version, "digest": model["digest"]}


def _offline_evidence() -> dict[str, Any]:
    interfaces = [name for _, name in socket.if_nameindex()]
    if interfaces != ["lo"]:
        raise ConfigError("Replay requires a loopback-only Linux network namespace")
    try:
        _get_json(f"{OLLAMA}/api/version")
    except (URLError, TimeoutError):
        return {"interfaces": interfaces, "ollama_reachable": False, "upstream_requests": 0}
    raise ConfigError("Ollama was reachable from the offline namespace")


def _engine(source: Path) -> Path:
    source = source.resolve()
    git = subprocess.run(
        ("git", "-C", str(source), "rev-parse", "HEAD"), capture_output=True, timeout=10,
        encoding="utf-8", check=False,
    )
    clean = subprocess.run(
        ("git", "-C", str(source), "-c", "core.autocrlf=true", "diff", "--quiet", "HEAD", "--", "src/replay"),
        capture_output=True, timeout=10, check=False,
    )
    if git.stdout.strip() != COMMIT or clean.returncode or not (source / "src/replay/proxy.py").is_file():
        raise ConfigError(f"Expected an unmodified AgentSysPerf checkout at {COMMIT}")
    return source


def _local_env() -> dict[str, str]:
    allowed = ("PATH", "HOME", "LANG", "LC_ALL", "XDG_CACHE_HOME", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR")
    return {
        **{name: os.environ[name] for name in allowed if name in os.environ},
        "OPENAI_API_KEY": "ollama-local-only", "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost", "HARBOR_TELEMETRY": "0", "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    }


@contextmanager
def _proxy(
    source: Path, fixture: Path, log: Path, mode: str, env: dict[str, str],
) -> Iterator[str]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    upstream = ("--upstream", f"{OLLAMA}/v1") if mode == "record" else ()
    with log.open("xb") as stream, subprocess.Popen(
        (*HARBOR, "python", "-m", "src.replay.proxy", "--mode", mode, "--host", "127.0.0.1",
         "--port", str(port), "--fixture", str(fixture), *upstream),
        env={**env, "PYTHONPATH": str(source)}, stdout=stream, stderr=stream, cwd=source,
    ) as process:
        try:
            deadline = time.monotonic() + 12
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    health = _get_json(f"{base}/healthz", timeout=0.5)
                except (URLError, TimeoutError):
                    time.sleep(0.1)
                    continue
                if health.get("mode") == mode:
                    yield base + "/v1"
                    return
                break
            raise ConfigError(f"AgentSysPerf proxy did not become ready. Check {log}")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


def _task_snapshot(task: Path) -> tuple[dict[str, bytes], dict[str, str]]:
    validate_id(task.name, "task folder")
    files = {name: (task / name).read_bytes() for name in TASK_FILES}
    return files, {name: hashlib.sha256(payload).hexdigest() for name, payload in files.items()}


def _fixture_rows(raw: bytes) -> list[dict[str, Any]]:
    try:
        rows = [json.loads(line) for line in raw.splitlines()]
    except (ValueError, UnicodeError) as exc:
        raise ConfigError("Invalid AgentSysPerf fixture JSON") from exc
    if any(
        not isinstance(row, dict) or not isinstance(row.get("trial_key"), str)
        or type(row.get("turn")) is not int or not isinstance(row.get("response"), dict)
        for row in rows
    ):
        raise ConfigError("Invalid AgentSysPerf fixture row")
    return rows


def _receipt(rows: list[dict[str, Any]], proxy_log: bytes, mode: str, network: dict[str, Any]) -> dict[str, Any]:
    action = "RECORD" if mode == "record" else "REPLAY"
    log = proxy_log.decode("utf-8", "replace")
    served = [
        (trial, int(turn)) for trial, turn in re.findall(rf"\bINFO {action} trial=(\S+) turn=(\d+)\b", log)
    ]
    expected = [(row["trial_key"], row["turn"]) for row in rows]
    misses = log.count("ERROR fixture miss:")
    complete = bool(expected) and served == expected and not misses
    return {
        "status": ("recorded" if complete else "error") if mode == "record" else ("matched" if complete else "mismatch"),
        "protocol": "openai_chat_completions_non_streaming", "matching": "canonical_first_user_message_and_turn",
        "engine": "AgentSysPerf", "commit": COMMIT, "latency_injected": False,
        "expected": len(expected), "served": len(served), "misses": misses,
        "turns": [{"trial_key": trial, "turn": turn} for trial, turn in served], **network,
    }


def run_ollama_trial(
    source: Path, data_root: Path, task_dir: Path | None, *, record: str | None = None,
) -> dict[str, Any]:
    """Record against local Ollama, or consume an archived fixture inside a network namespace."""
    data_root = data_root.resolve()
    source = _engine(source)
    mode = "replay" if record else "record"
    network: dict[str, Any] = {}
    if record:
        network = _offline_evidence()
        previous = RunArchive.open(data_root, record)
        previous.verify()
        recorded_inputs = previous._read_json("inputs.json")
        if previous._read_json("replay/receipt.json")["status"] != "recorded":
            raise ConfigError("The input archive has no complete recording")
        task_name = validate_id(recorded_inputs["task_folder"], "task folder")
        task_dir = task_dir or previous.path / "replay" / "tasks" / task_name
        model = recorded_inputs["recorded_model"]
        fixture = previous.path / FIXTURE
    else:
        model = _recording_model()
    if task_dir is None:
        raise ConfigError("A task directory is required for recording")
    task_files, task_hashes = _task_snapshot(task_dir)
    job = f"terminus-2-ollama-{mode}-{uuid4().hex[:12]}"
    output = data_root / "harbor-recordings" / job
    output.mkdir(parents=True, exist_ok=False)
    snapshot = output / "tasks" / task_dir.name
    for name, body in task_files.items():
        entry = snapshot / name
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_bytes(body)
    log = output / "proxy.log"
    if not record:
        fixture = output / "fixture.jsonl"
    env = _local_env()
    with _proxy(source, fixture, log, mode, env) as endpoint:
        trial, code, observation = run_terminus_trial(
            snapshot, data_root, job, env, "openai/" + MODEL, endpoint,
            "--ak", "temperature=0", "--ak", "reasoning_effort=none",
            "--ak", f'llm_call_kwargs={{"seed":0,"max_tokens":{OUTPUT_LIMIT}}}',
            "--ak", f'model_info={{"max_input_tokens":8192,"max_output_tokens":{OUTPUT_LIMIT}}}',
        )
    fixture_bytes = fixture.read_bytes() if fixture.is_file() else b""
    proxy_log = log.read_bytes()
    rows = _fixture_rows(fixture_bytes)
    receipt = _receipt(rows, proxy_log, mode, network)
    provider = None
    if not record:
        provider = output / "provider-usage.json"
        provider.write_text(json.dumps({"attempts": [
            {"request": index, "status": 200, "output_limit": OUTPUT_LIMIT,
             "usage": row["response"].get("usage", {}), "latency_ms": row.get("latency_ms")}
            for index, row in enumerate(rows, 1)
        ]}), encoding="utf-8")
    evidence = HarborReplayEvidence(
        config={"mode": "ollama_" + mode, "model": MODEL, "harbor_version": "0.28.0", "max_turns": 2,
                "model_options": {"seed": 0, "temperature": 0, "reasoning_effort": "none", "output_limit": OUTPUT_LIMIT}},
        inputs={"recorded_model": model, "task_folder": task_dir.name, "task_files_sha256": task_hashes,
                "fixture_sha256": hashlib.sha256(fixture_bytes).hexdigest(), "recording_reference": record},
        receipt=receipt,
        files={
            FIXTURE: fixture_bytes, "replay/proxy.log": proxy_log,
            **{f"replay/tasks/{task_dir.name}/{name}": body for name, body in task_files.items()},
        },
    )
    outcome = import_harbor(
        trial, data_root, experiment_id=f"harbor-ollama-{mode}", provider_usage=provider,
        runtime=observation, replay_evidence=evidence,
    )
    return {**outcome, "harbor_job_id": job, "harbor_exit_code": code}
