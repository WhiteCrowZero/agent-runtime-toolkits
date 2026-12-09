"""Common project-owned lifecycle for external Harness adapters."""
from __future__ import annotations
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib, json, os
from pathlib import Path
import subprocess, time
from tempfile import TemporaryFile
from threading import Event, Thread
from typing import Any
from uuid import uuid4
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.collectors.normalize import normalize_samples
from agent_runtime_toolkits.collectors.process_tree import sample_process_tree
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses import get_adapter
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
    return selector, profile.model_name, secret

def _run_labels(run_id: str, role: str) -> list[str]:
    return docker("container", "ls", "-aq", "--no-trunc", "--filter", f"label=agent-runtime-toolkits.run={run_id}",
                  "--filter", f"label=agent-runtime-toolkits.role={role}").splitlines()

def _redact(payload: bytes, secret: str) -> bytes:
    return payload.replace(secret.encode("utf-8"), b"[REDACTED]") if secret else payload

def run_harness(config_path: Path, data_root: Path, *, task: str | None = None, workspace: Path | None = None,
                harness_path: Path | None = None, expected_file: str | None = None,
                expected_content: str | None = None) -> dict[str, Any]:
    config = load_harness_config(config_path)
    project_root = config.path.parents[1].parent
    selector, model, secret = _selected_model(config, project_root)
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
        "harness_source": {"path": str(source.path), "version": source.version, "revision": source.revision, "git_dirty": source.git_dirty},
        "agent_config": yaml_rel, "task_timeout_s": config.task_timeout_s, "collection_interval_ms": config.collection_interval_ms,
        "model_name": model, "model_key_selector": selector, "model_key_environment": config.model_profiles[selector].litellm_api_key_env,
        "model_cost_limit": config.model_cost_limit, "model_step_limit": config.model_step_limit,
        "resources": asdict(config.resources), "environment_image": config.environment_image,
        "workspace": str(workspace_real), "smoke": is_smoke,
    })
    archive.write_json("inputs.json", {"task_sha256": hashlib.sha256(task_text.encode("utf-8")).hexdigest(),
        "task": _redact(task_text.encode("utf-8"), secret).decode("utf-8"), "expected_file": expected_file, "expected_content": expected_content,
        "source_path": str(source.path), "source_revision": source.revision})

    process = sampler = task_container = container_image = None
    before: dict[str, Any] = {}; after: dict[str, Any] = {}; sampler_receipt: dict[str, Any] = {}; end_snapshot_error: str | None = None
    process_samples = control / "host-samples.jsonl"
    host_stop = Event(); host_thread: Thread | None = None
    execution = "launch_error"; validation = "not_run"; exit_code = None; errors: list[str] = []
    started_ns = time.monotonic_ns(); finished_ns = started_ns; launched = False; timed_out = False
    stdout_bytes = stderr_bytes = b""; engine: dict[str, str] = {}; image_meta = None
    out_stream = err_stream = None
    try:
        engine = docker_info()
        archive.bind_daemon(engine["daemon_id"])
        if engine["cgroup_version"] != "2": raise DockerError("Harness runs require Docker cgroup v2")
        container_image = local_image(config.environment_image); image_meta = asdict(container_image)
        docker("image", "inspect", config.environment_image)
        (runtime / "agent-config.yaml").write_text(resolved_yaml, encoding="utf-8")
        (runtime / "global").mkdir(exist_ok=True)
        base_env = {"PATH": os.environ.get("PATH", ""), "LANG": os.environ.get("LANG", "C.UTF-8"),
                    "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8")}
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
            if name in os.environ:
                base_env[name] = os.environ[name]
        env = adapter.build_environment(base_env=base_env, runtime_dir=runtime, config_path=runtime / "agent-config.yaml",
                                        model_name=model, profile=config.model_profiles[selector], api_key=secret)
        command = adapter.build_command(source, task=task_text, model=model,
                                        config_path=runtime / "agent-config.yaml", cost_limit=config.model_cost_limit)
        with TemporaryFile() as out_stream, TemporaryFile() as err_stream:
            process = subprocess.Popen(command, cwd=source.path, env=env, stdout=out_stream, stderr=err_stream)
            launched = True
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
                if now >= next_check:
                    try:
                        found = _run_labels(archive.run_id, adapter.task_container_role)
                        if len(found) > 1: raise DockerError("Multiple task containers carry this run ID")
                        if found and task_container is None:
                            task_container = container_id(found[0])
                            pid = container_state(task_container).get("Pid")
                            if type(pid) is int and pid > 0:
                                before = read_namespace(container_image, task_container, pid)
                                expected = {"cpu.max": f"{config.resources.cpu_millis * 100} 100000",
                                    "memory.max": str(config.resources.memory_mib * 1024 * 1024),
                                    "memory.swap.max": str(config.resources.swap_mib * 1024 * 1024),
                                    "pids.max": str(config.resources.pids_max)}
                                for key, value in expected.items():
                                    if before.get("files", {}).get(key, {}).get("text") != value: raise DockerError(f"Effective cgroup limit differs for {key}")
                                sampler = start_sampler(container_image, task_container, pid, str(control), config.collection_interval_ms,
                                                        config.task_timeout_s + 20, archive.run_id)
                    except DockerError as exc: errors.append(str(exc))
                    next_check = now + 0.15
                time.sleep(0.05)
            exit_code = process.wait(); execution = "timeout" if timed_out else ("completed" if exit_code == 0 else "exited_error")
            finished_ns = time.monotonic_ns()
            if task_container:
                try:
                    pid = container_state(task_container).get("Pid")
                    if type(pid) is int and pid > 0: after = read_namespace(container_image, task_container, pid)
                except (DockerError, TypeError, ValueError) as exc: end_snapshot_error = str(exc)
            if sampler is not None:
                (control / "stop-sampling").touch(); receipt = control / "sampler-receipt.json"
                wait_until = time.monotonic() + 5
                while not receipt.is_file() and time.monotonic() < wait_until: time.sleep(0.05)
                if receipt.is_file(): sampler_receipt = json.loads(receipt.read_text(encoding="utf-8"))
            if not after and end_snapshot_error:
                raw_path = control / "samples.raw.jsonl"
                if raw_path.is_file():
                    try:
                        for line in reversed(raw_path.read_text(encoding="utf-8").splitlines()):
                            candidate = json.loads(line)
                            if isinstance(candidate, dict) and isinstance(candidate.get("files"), dict):
                                after = candidate
                                after["snapshot_source"] = "periodic_sampler_final"
                                break
                    except (OSError, ValueError):
                        pass
                if not after:
                    errors.append(f"Final cgroup snapshot unavailable: {end_snapshot_error}")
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
        if sampler is not None:
            try: docker("container", "rm", "-f", sampler)
            except DockerError as exc: errors.append(str(exc))
        try:
            for owned in _run_labels(archive.run_id, adapter.task_container_role): docker("container", "rm", "-f", container_id(owned))
        except DockerError as exc: errors.append(str(exc))

    archive.transition("finalizing")
    if process_samples.is_file(): archive.write_bytes(f"instances/{adapter_id}/host-process-samples.jsonl", process_samples.read_bytes())
    archive.write_bytes(f"instances/{adapter_id}/stdout.log", stdout_bytes); archive.write_bytes(f"instances/{adapter_id}/stderr.log", stderr_bytes)
    for artifact_name, artifact_path in adapter.native_artifacts(workspace_real, runtime).items():
        if artifact_path.is_file():
            archive.write_bytes(f"instances/{adapter_id}/{artifact_name}", _redact(artifact_path.read_bytes(), secret))
    if execution == "completed" and expected_file is not None and expected_content is not None:
        try: validation = "passed" if (workspace_real / expected_file).read_text(encoding="utf-8") == expected_content else "failed"
        except (OSError, UnicodeError): validation = "failed"
    elif execution == "completed": validation = "not_configured"
    archive.write_json("environment.json", {**discover(), "docker": engine})
    archive.write_json("inputs.resolved.json", {"image": image_meta, "source": {"path": str(source.path), "revision": source.revision, "version": source.version},
                                                  "selected_model_profile": selector})
    archive.write_json(f"instances/{adapter_id}/cgroup-start.json", before); archive.write_json(f"instances/{adapter_id}/cgroup-end.json", after)
    coverage: dict[str, Any] = {"container_observed": task_container is not None, "cgroup_start": bool(before), "cgroup_end": bool(after),
                                "periodic_sampling": bool(sampler_receipt), "host_process_sampling": process_samples.is_file(),
                                "cgroup_end_source": after.get("snapshot_source", "on_demand") if after else None}
    summary: dict[str, Any] = {}
    if sampler_receipt: summary.update({k: sampler_receipt[k] for k in ("collector_cpu_ns", "collector_peak_rss_bytes") if k in sampler_receipt})
    raw_samples = control / "samples.raw.jsonl"
    if task_container and raw_samples.is_file():
        coverage_norm, summary_norm = normalize_samples(archive, f"instances/{adapter_id}/control/samples.raw.jsonl", adapter_id,
            before.get("t_mono_ns", started_ns), finished_ns, config.collection_interval_ms, clock_origin="task_start", root_role="harness_container")
        coverage.update(coverage_norm); summary.update(summary_norm)
        archive.write_bytes(f"instances/{adapter_id}/resource-samples.raw.jsonl", raw_samples.read_bytes())
    result = {"schema_version": 1, "execution_status": execution, "validation_status": validation,
        "collection_status": "complete" if coverage["periodic_sampling"] else ("partial" if task_container else "not_started"),
        "replay_status": "not_applicable", "launched": launched, "exit_code": exit_code,
        "signal": -exit_code if exit_code is not None and exit_code < 0 else None,
        "flags": {"measurement_eligible": not is_smoke and execution == "completed" and validation == "passed" and coverage["periodic_sampling"],
                  "smoke": is_smoke, "harness_git_dirty": source.git_dirty},
        "timing": {"run_wall_ns": max(0, finished_ns-started_ns)}, "summary": summary, "coverage": coverage, "errors": errors}
    archive.write_json("result.json", result)
    artifacts = tuple(p.relative_to(archive.path).as_posix() for p in archive.path.rglob("*")
                      if p.is_file() and p.name not in ("manifest.json", "checksums.sha256"))
    archive.seal(artifacts, coverage)
    return {"reference": archive.reference, "archive": str(archive.path), "result": result}
