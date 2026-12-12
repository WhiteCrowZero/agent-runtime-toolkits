"""Common project-owned lifecycle for external Harness adapters."""
from __future__ import annotations
from dataclasses import asdict
from datetime import datetime, timezone
import json, os
from pathlib import Path
import subprocess, time
from tempfile import TemporaryFile
from threading import Event, Thread
from typing import Any
from uuid import uuid4
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.collectors.process_tree import sample_process_tree
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.base import COLLECTION_READY_FILE
from agent_runtime_toolkits.harnesses.config import HarnessConfig, load_harness_config
from agent_runtime_toolkits.runtimes.docker import DockerError, container_id, container_state, docker, docker_info, local_image, read_namespace, start_sampler

def _dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try: lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc: raise ConfigError(f"Project .env is not readable at {path}: {exc}") from exc
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"): continue
        if line.startswith("export "): line = line[7:].lstrip()
        name, equal, value = line.partition("=")
        name = name.strip()
        if not equal or not name or not (name[0].isalpha() or name[0] == "_") or not all(c.isalnum() or c == "_" for c in name):
            raise ConfigError(f"Invalid .env assignment on line {number}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'): value = value[1:-1]
        elif " #" in value: value = value.partition(" #")[0].rstrip()
        values[name] = value
    return values

def _selected_model(config: HarnessConfig, project_root: Path) -> tuple[str, str, str]:
    values = _dotenv(project_root / ".env")
    selector = values.get("MODEL_API_KEY_ENV", "").strip()
    if not selector: raise ConfigError(f"MODEL_API_KEY_ENV is missing in {project_root / '.env'}")
    if selector not in config.model_profiles: raise ConfigError(f"No model_profiles entry for selected key variable {selector}")
    profile = config.model_profiles[selector]
    secret = values.get(selector, "").strip()
    if not secret: raise ConfigError(f"Selected key variable {selector} is empty in project .env")
    return profile.litellm_api_key_env, profile.model_name, secret

def _run_labels(run_id: str, role: str) -> list[str]:
    return docker("container", "ls", "-aq", "--no-trunc", "--filter", f"label=agent-runtime-toolkits.run={run_id}",
                  "--filter", f"label=agent-runtime-toolkits.role={role}").splitlines()

def _redact(payload: bytes, secret: str) -> bytes:
    return payload.replace(secret.encode("utf-8"), b"[REDACTED]") if secret else payload

def _wait_for_sampler(sampler: str, path: Path) -> None:
    deadline = time.monotonic() + 5
    while not path.is_file():
        if time.monotonic() >= deadline or not container_state(sampler).get("Running"):
            if path.is_file():
                return
            logs = docker("container", "logs", "--tail", "20", sampler, include_stderr=True)
            raise DockerError(f"Sampler did not publish {path.name}: {logs or 'no output in Docker logs'}")
        time.sleep(0.1)

def _has_cgroup_snapshot(snapshot: Any) -> bool:
    if not isinstance(snapshot, dict) or type(snapshot.get("t_mono_ns")) is not int:
        return False
    files = snapshot.get("files")
    cpu = files.get("cpu.stat") if isinstance(files, dict) else None
    return isinstance(cpu, dict) and cpu.get("availability") == "ok"

def _last_periodic_snapshot(raw_samples: Path) -> dict[str, Any]:
    last = {}
    if raw_samples.is_file():
        with raw_samples.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    candidate = json.loads(line)
                except ValueError:
                    continue
                if _has_cgroup_snapshot(candidate):
                    last = candidate
    return last

def run_harness(config_path: Path, data_root: Path, *, task: str | None = None, workspace: Path | None = None,
                harness_path: Path | None = None, expected_file: str | None = None,
                expected_content: str | None = None) -> dict[str, Any]:
    # 读取、记录配置
    config = load_harness_config(config_path)
    project_root = config.path.parents[1].parent
    api_key_env, model, secret = _selected_model(config, project_root)
    adapter = get_adapter(config.harness_id)
    source = adapter.inspect_source(harness_path.resolve() if harness_path else config.source_path)
    is_smoke = task is None
    task_text = config.smoke["task"] if is_smoke else task
    if not task_text: raise ConfigError("Task text cannot be empty")
    if is_smoke:
        expected_file, expected_content = config.smoke["expected_file"], config.smoke["expected_content"]
    if (expected_file is None) != (expected_content is None): raise ConfigError("--expect-file and --expect-content must be supplied together")
    if expected_file is not None:
        relative_expected = Path(expected_file)
        if relative_expected.is_absolute() or ".." in relative_expected.parts:
            raise ConfigError("Expected file must stay inside the task workspace")
    run_workspace = workspace.resolve() if workspace else config.workspace_root / f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:10]}"
    run_workspace.mkdir(parents=True, exist_ok=True)
    workspace_real = run_workspace.resolve(strict=True)
    if workspace_real == Path("/") or not workspace_real.is_dir(): raise ConfigError("Workspace must resolve to a writable directory")
    adapter_id = config.harness_id
    archive = RunArchive.create(data_root, config.experiment_id, [{"instance_id": adapter_id, "harness": adapter_id}], backend="docker")
    archive.transition("preparing")
    control = archive.path / "instances" / adapter_id / "control"
    control.mkdir(parents=True)
    runtime = project_root / ".runtime" / "harnesses" / adapter_id / archive.run_id
    runtime.mkdir(parents=True, exist_ok=False)
    resolved_yaml = adapter.render_config(config.agent_config, workspace=workspace_real, runtime_dir=runtime,
                                         run_id=archive.run_id, config=config)
    yaml_rel = f"instances/{adapter_id}/agent-config.resolved.yaml"
    archive.write_bytes(yaml_rel, resolved_yaml.encode("utf-8"))
    archive.write_json("config.resolved.json", {
        "schema_version": 1, "experiment_id": config.experiment_id, "harness_id": adapter_id,
        "harness_source": {"path": str(source.path), "version": source.version},
        "agent_config": yaml_rel, "task_timeout_s": config.task_timeout_s, "collection_interval_ms": config.collection_interval_ms,
        "model_name": model, "model_cost_limit": config.model_cost_limit, "model_step_limit": config.model_step_limit,
        "resources": asdict(config.resources), "environment_image": config.environment_image,
        "workspace": str(workspace_real), "smoke": is_smoke,
    })
    archive.write_json("inputs.json", {"task": _redact(task_text.encode("utf-8"), secret).decode("utf-8"),
        "expected_file": expected_file, "expected_content": expected_content,
        "source_path": str(source.path)})

    process = sampler = task_container = container_image = task_pid = None
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    sampler_receipt: dict[str, Any] = {}
    limits_verified = False
    baseline_seen_ns = None
    raw_samples = control / "samples.raw.jsonl"
    process_samples = control / "host-samples.jsonl"
    host_stop = Event(); host_thread: Thread | None = None
    execution = "launch_error"; validation = "not_run"; exit_code = None; errors: list[str] = []
    started_ns = time.monotonic_ns(); finished_ns = started_ns; launched = False; timed_out = False
    stdout_bytes = stderr_bytes = b""; engine: dict[str, str] = {}
    try:
        engine = docker_info()
        archive.bind_daemon(engine["daemon_id"])
        if engine["cgroup_version"] != "2": raise DockerError("Harness runs require Docker cgroup v2")
        container_image = local_image(config.environment_image)
        (runtime / "agent-config.yaml").write_text(resolved_yaml, encoding="utf-8")
        (runtime / "global").mkdir(exist_ok=True)
        base_env = {"PATH": os.environ.get("PATH", ""), "LANG": os.environ.get("LANG", "C.UTF-8"),
                    "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8")}
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
            if name in os.environ:
                base_env[name] = os.environ[name]
        env = adapter.build_environment(base_env=base_env, runtime_dir=runtime, config_path=runtime / "agent-config.yaml",
                                        model_name=model, api_key_env=api_key_env, api_key=secret)
        command = adapter.build_command(source, task=task_text, model=model,
                                        config_path=runtime / "agent-config.yaml", cost_limit=config.model_cost_limit)

        with TemporaryFile() as out_stream, TemporaryFile() as err_stream:
            # 启动Mini-SWE-Agent
            # 之后agent进程中，Mini 创建任务容器，Mini 通过 docker exec 在容器中执行 Agent 生成的命令
            process = subprocess.Popen(command, cwd=source.path, env=env, stdout=out_stream, stderr=err_stream)
            launched = True
            # 开启后台采样线程，记录 Mini 进程资源情况
            host_thread = Thread(target=sample_process_tree, args=(process.pid, process_samples, host_stop, config.collection_interval_ms), daemon=True)
            host_thread.start()
            deadline = time.monotonic() + config.task_timeout_s; next_check = 0.0
            while process.poll() is None:
                now = time.monotonic()
                if now >= deadline:
                    timed_out = True; process.terminate()
                    try: process.wait(timeout=5)
                    except subprocess.TimeoutExpired: process.kill(); process.wait()
                    break
                if task_pid is None and now >= next_check:
                    try:
                        found = _run_labels(archive.run_id, adapter.task_container_role)
                        if len(found) > 1: raise DockerError("Multiple task containers carry this run ID")
                        if found:
                            task_container = container_id(found[0])
                            pid = container_state(task_container).get("Pid")
                            if type(pid) is int and pid > 0:
                                task_pid = pid
                                try:
                                    sampler = start_sampler(container_image, task_container, task_pid, str(control),
                                                            config.collection_interval_ms, config.task_timeout_s + 20, archive.run_id)
                                    _wait_for_sampler(sampler, control / "sampler-ready")
                                    with raw_samples.open(encoding="utf-8") as stream:
                                        initial = json.loads(stream.readline())
                                    if not _has_cgroup_snapshot(initial):
                                        raise DockerError("Sampler did not record valid initial cgroup counters")
                                except (DockerError, OSError, ValueError) as exc:
                                    errors.append(f"Periodic sampler failed to start: {exc}")
                                    initial = read_namespace(container_image, task_container, task_pid)
                                if not _has_cgroup_snapshot(initial):
                                    raise DockerError("Initial cgroup counters are unavailable")
                                before = initial
                                baseline_seen_ns = time.monotonic_ns()
                                expected = {"cpu.max": f"{config.resources.cpu_millis * 100} 100000",
                                    "memory.max": str(config.resources.memory_mib * 1024 * 1024),
                                    "memory.swap.max": str(config.resources.swap_mib * 1024 * 1024),
                                    "pids.max": str(config.resources.pids_max)}
                                for key, value in expected.items():
                                    if before["files"].get(key, {}).get("text") != value:
                                        raise DockerError(f"Effective cgroup limit differs for {key}")
                                limits_verified = True
                    except DockerError as exc:
                        errors.append(str(exc))
                    if task_pid is not None and time.monotonic() < deadline:
                        archive.transition("running")
                        (runtime / COLLECTION_READY_FILE).touch()
                    next_check = now + 0.15
                time.sleep(0.05)
            exit_code = process.wait(); execution = "timeout" if timed_out else ("completed" if exit_code == 0 else "exited_error")
            finished_ns = time.monotonic_ns()
            out_stream.seek(0); err_stream.seek(0)
            stdout_bytes, stderr_bytes = _redact(out_stream.read(), secret), _redact(err_stream.read(), secret)
    except (OSError, DockerError, ConfigError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        errors.append(str(exc).replace(secret, "[REDACTED]") if secret else str(exc))
        if launched and process is not None and process.poll() is None:
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired: process.kill(); process.wait()
        execution = "timeout" if timed_out else ("launch_error" if not launched else "exited_error")
        exit_code = process.returncode if process is not None else None; finished_ns = time.monotonic_ns()
    except KeyboardInterrupt:
        execution = "cancelled"; errors.append("Interrupted by caller")
        if process is not None and process.poll() is None: process.terminate(); process.wait(timeout=5)
        finished_ns = time.monotonic_ns()
    finally:
        host_stop.set()
        if host_thread is not None: host_thread.join(timeout=3)
        if task_pid is not None:
            try:
                if container_state(task_container).get("Pid") != task_pid:
                    raise DockerError("Task container no longer has its initial daemon PID")
                final = read_namespace(container_image, task_container, task_pid)
                if not _has_cgroup_snapshot(final):
                    raise DockerError("Final cgroup counters are unavailable")
                after = final
            except DockerError as exc:
                errors.append(f"Final cgroup snapshot unavailable: {exc}")
        if sampler is not None:
            try:
                (control / "stop-sampling").touch()
                receipt = control / "sampler-receipt.json"
                _wait_for_sampler(sampler, receipt)
                value = json.loads(receipt.read_text(encoding="utf-8"))
                if not isinstance(value, dict):
                    raise ValueError("Invalid sampler receipt")
                sampler_receipt = value
                if value.get("stop_reason") != "stop_requested":
                    errors.append(f"Periodic sampler ended early: {value.get('stop_reason')}")
            except (DockerError, OSError, ValueError) as exc:
                errors.append(f"Periodic sampler did not finish cleanly: {exc}")
            try: docker("container", "rm", "-f", sampler)
            except DockerError as exc: errors.append(str(exc))
        try:
            for owned in _run_labels(archive.run_id, adapter.task_container_role): docker("container", "rm", "-f", container_id(owned))
        except DockerError as exc: errors.append(str(exc))

    archive.transition("finalizing")
    archive.write_bytes(f"instances/{adapter_id}/stdout.log", stdout_bytes); archive.write_bytes(f"instances/{adapter_id}/stderr.log", stderr_bytes)
    for artifact_name, artifact_path in adapter.native_artifacts(workspace_real, runtime).items():
        if artifact_path.is_file():
            archive.write_bytes(f"instances/{adapter_id}/{artifact_name}", _redact(artifact_path.read_bytes(), secret))
    if execution == "completed" and expected_file is not None and expected_content is not None:
        try: validation = "passed" if (workspace_real / expected_file).read_bytes() == expected_content.encode("utf-8") else "failed"
        except OSError: validation = "failed"
    elif execution == "completed": validation = "not_configured"
    archive.write_json("environment.json", {**discover(), "docker": engine})
    end_source = "on_demand" if after else None
    if not after:
        after = _last_periodic_snapshot(raw_samples)
        if after:
            end_source = after["snapshot_source"] = "last_periodic_sample"
    archive.write_json(f"instances/{adapter_id}/cgroup-start.json", before); archive.write_json(f"instances/{adapter_id}/cgroup-end.json", after)
    coverage: dict[str, Any] = {
        "container_observed": task_container is not None,
        "limits_verified": limits_verified, "cgroup_start": bool(before), "cgroup_end": end_source == "on_demand",
        "periodic_sampling": False, "sample_count": 0, "host_process_sampling": process_samples.is_file(),
        "cgroup_end_source": end_source, "sampler_stop_reason": sampler_receipt.get("stop_reason"),
    }
    summary: dict[str, Any] = {}
    if sampler_receipt: summary.update({k: sampler_receipt[k] for k in ("collector_cpu_ns", "collector_peak_rss_bytes") if k in sampler_receipt})
    sample_total = sampler_receipt.get("samples", 0)
    if type(sample_total) is int and sample_total > 0 and baseline_seen_ns is not None:
        expected_samples = max(
            1, (finished_ns - baseline_seen_ns) // (config.collection_interval_ms * 1_000_000)
        )
        coverage.update({
            "periodic_sampling": True,
            "sample_count": sample_total,
            "expected_sample_count": expected_samples,
            "sample_coverage": min(1.0, sample_total / expected_samples),
            "sample_interval_ms": config.collection_interval_ms,
        })
    collection_complete = (
        limits_verified and coverage["cgroup_end"] and coverage["host_process_sampling"]
        and coverage["sampler_stop_reason"] == "stop_requested" and coverage["periodic_sampling"]
        and coverage["sample_coverage"] >= 0.95
    )
    result = {"schema_version": 1, "execution_status": execution, "validation_status": validation,
        "collection_status": "complete" if collection_complete else ("partial" if launched else "not_started"),
        "replay_status": "not_applicable", "launched": launched, "exit_code": exit_code,
        "signal": -exit_code if exit_code is not None and exit_code < 0 else None,
        "flags": {"measurement_eligible": not is_smoke and execution == "completed" and validation == "passed" and collection_complete,
                  "smoke": is_smoke},
        "timing": {"run_wall_ns": max(0, finished_ns-started_ns)}, "summary": summary, "coverage": coverage,
        "errors": [_redact(error.encode("utf-8"), secret).decode("utf-8") for error in errors]}
    archive.write_json("result.json", result)
    artifacts = tuple(p.relative_to(archive.path).as_posix() for p in archive.path.rglob("*")
                      if p.is_file() and p.name != "manifest.json")
    archive.seal(artifacts, coverage)
    return {"reference": archive.reference, "archive": str(archive.path), "result": result}
