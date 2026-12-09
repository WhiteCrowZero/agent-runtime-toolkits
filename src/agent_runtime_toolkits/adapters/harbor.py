"""Archive a completed or failed Harbor trial and its ATIF event metadata."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.collectors.harbor_runtime import HarborObservation
from agent_runtime_toolkits.collectors.normalize import normalize_samples
from agent_runtime_toolkits.config import ConfigError


TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "cached_tokens")


@dataclass(frozen=True, slots=True)
class HarborTrialEvidence:
    config: dict[str, Any]
    inputs: dict[str, Any]
    receipt: dict[str, Any] | None
    files: dict[str, bytes]


HarborReplayEvidence = HarborTrialEvidence


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _identifier(value: Any) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= 240 and value.isprintable() else None


def _load(path: Path) -> tuple[dict[str, Any], str]:
    try:
        data = path.read_bytes()
        document = json.loads(data)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ConfigError(f"Cannot read Harbor JSON: {path.name}") from exc
    if not isinstance(document, dict):
        raise ConfigError(f"Expected a JSON object in {path.name}")
    return document, hashlib.sha256(data).hexdigest()


def _utc_timestamp(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        time = datetime.fromisoformat(value)
    except ValueError:
        return None
    return time.astimezone(timezone.utc).isoformat() if time.utcoffset() is not None else None


def _duration(stage: dict[str, Any]) -> int | None:
    start = _utc_timestamp(stage.get("started_at"))
    finish = _utc_timestamp(stage.get("finished_at"))
    if start is None or finish is None:
        return None
    elapsed = datetime.fromisoformat(finish) - datetime.fromisoformat(start)
    if elapsed.days < 0:
        return None
    return ((elapsed.days * 86_400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds) * 1_000


def _tokens(fields: dict[str, Any], prefix: str = "") -> dict[str, int]:
    return {
        field: value
        for field in TOKEN_FIELDS
        if type(value := fields.get(prefix + field)) is int and value >= 0
    }


def _provider_usage(path: Path) -> dict[str, Any]:
    raw, digest = _load(path)
    records = raw.get("attempts")
    if not isinstance(records, list) or not all(isinstance(entry, dict) for entry in records):
        raise ConfigError("Provider usage file must contain an attempts array")
    return {
        "source_sha256": digest,
        "attempts": [{
            "request": row.get("request") if type(row.get("request")) is int else None,
            "started_utc": _utc_timestamp(row.get("started_utc")),
            "finished_utc": _utc_timestamp(row.get("finished_utc")),
            "status": row.get("status") if type(row.get("status")) is int else None,
            "output_limit": row.get("output_limit") if type(row.get("output_limit")) is int else None,
            "latency_ms": row.get("latency_ms") if type(row.get("latency_ms")) is int else None,
            "total_tokens": total if type(total := _object(row.get("usage")).get("total_tokens")) is int and total >= 0 else None,
            "usage": _tokens(_object(row.get("usage"))),
        } for row in records],
    }


def _cpu_quota_millis(quota: str | None) -> float | None:
    fields = quota.split() if quota else []
    if len(fields) == 2 and all(field.isdigit() for field in fields) and int(fields[1]) > 0:
        return int(fields[0]) * 1000 / int(fields[1])
    return None


def _archive_runtime(
    archive: RunArchive, runtime: HarborObservation, instance_id: str,
) -> tuple[list[str], dict[str, Any], dict[str, Any]]:
    raw_path = runtime.path / "samples.raw.jsonl"
    if not raw_path.is_file():
        limits = runtime.path / "limits.json"
        if not limits.is_file():
            return [], {"runtime_warnings": runtime.warnings}, {}
        snapshot, _ = _load(limits)
        name = f"instances/{instance_id}/limits.json"
        archive.write_bytes(name, limits.read_bytes())
        identity = runtime.path / "identity.json"
        metadata_path = f"instances/{instance_id}/runtime-observation.json"
        archive.write_json(metadata_path, {
            "job_id": runtime.job_id, "window": "limits_only", "warnings": runtime.warnings,
            **({"identity.json": _load(identity)[0]} if identity.is_file() else {}),
        })
        quota = _object(_object(snapshot.get("files")).get("cpu.max")).get("text")
        return [name, metadata_path], {
            "runtime_samples": "limits_only", "runtime_warnings": runtime.warnings,
        }, {"observed_cpu_millis": _cpu_quota_millis(quota), "sample_data_bytes": 0,
            "collector_cpu_ns": snapshot.get("collector_cpu_ns"),
            "collector_peak_rss_bytes": snapshot.get("collector_peak_rss_bytes")}
    name = f"instances/{instance_id}/samples.raw.jsonl"
    content = raw_path.read_bytes()
    archive.write_bytes(name, content)
    stamps = []
    quotas = set()
    for line in content.splitlines():
        try:
            snapshot = _object(json.loads(line))
        except (ValueError, UnicodeError):
            continue
        when = snapshot.get("t_mono_ns")
        if type(when) is int:
            stamps.append(when)
            quotas.add(_object(_object(snapshot.get("files")).get("cpu.max")).get("text"))
    extra = [name]
    if not stamps:
        return extra, {"runtime_warnings": runtime.warnings}, {}
    coverage, summary = normalize_samples(
        archive, name, instance_id, min(stamps), max(stamps), runtime.sample_interval_ms,
        clock_origin="first_container_sample", root_role="container_main",
    )
    extra.append(f"instances/{instance_id}/resource-samples.jsonl")
    metadata = {
        "job_id": runtime.job_id, "window": "observed_container_window",
        "warnings": runtime.warnings,
    }
    for name in ("identity.json", "sampler-receipt.json"):
        record = runtime.path / name
        if record.is_file():
            metadata[name] = _load(record)[0]
    metadata_path = f"instances/{instance_id}/runtime-observation.json"
    archive.write_json(metadata_path, metadata)
    extra.append(metadata_path)
    coverage.update(runtime_samples="sampled_container_window", runtime_warnings=runtime.warnings)
    if len(quotas) == 1:
        summary["observed_cpu_millis"] = _cpu_quota_millis(next(iter(quotas)))
    receipt = metadata.get("sampler-receipt.json", {})
    for key in ("collector_cpu_ns", "collector_peak_rss_bytes"):
        if type(receipt.get(key)) is int:
            summary[key] = receipt[key]
    summary["sample_data_bytes"] = len(content)
    return extra, coverage, summary


def _archive_host(
    archive: RunArchive, runtime: HarborObservation, instance_id: str,
) -> tuple[list[str], dict[str, Any], dict[str, Any]]:
    source = runtime.path / "host-samples.jsonl"
    if not source.is_file():
        return [], {}, {}
    content = source.read_bytes()
    name = f"instances/{instance_id}/host-process-samples.jsonl"
    archive.write_bytes(name, content)
    samples = [json.loads(line) for line in content.splitlines()]
    observed = [sample for sample in samples if sample["processes"]]
    coverage = {
        "host_sample_count": len(observed), "host_scope": "harbor_host_process_tree",
        "host_samples_with_skipped_processes": sum(sample["skipped_processes"] > 0 for sample in samples),
    }
    if not observed:
        return [name], coverage, {}
    cpu_by_process = {}
    for sample in observed:
        for process in sample["processes"]:
            identity = (process["pid"], process["create_time_s"])
            cpu_by_process[identity] = max(cpu_by_process.get(identity, 0), process["cpu_usec"])
    summary = {
        "host_process_cpu_observed_usec": sum(cpu_by_process.values()),
        "host_process_rss_sum_sample_max_bytes": max(
            sum(process["rss_bytes"] for process in sample["processes"]) for sample in observed
        ),
        "host_process_count_sample_max": max(len(sample["processes"]) for sample in observed),
        "host_thread_count_sample_max": max(
            sum(process["thread_count"] for process in sample["processes"]) for sample in observed
        ),
    }
    return [name], coverage, summary


def import_harbor(
    trial_dir: Path, data_root: Path, *, experiment_id: str, provider_usage: Path | None = None,
    offline_fixture: dict[str, int] | None = None,
    runtime: HarborObservation | None = None,
    replay_evidence: HarborTrialEvidence | None = None,
) -> dict[str, Any]:
    trial, trial_hash = _load(trial_dir / "result.json")
    trial_name = _identifier(trial.get("trial_name"))
    if trial_name is None:
        raise ConfigError("Expected a Harbor trial directory with a trial_name in result.json")
    path = trial_dir / "agent" / "trajectory.json"
    trace, trace_hash = _load(path) if path.is_file() else ({}, None)
    if trace_hash is not None and (
        not isinstance(trace.get("steps"), list)
        or not all(isinstance(step, dict) for step in trace["steps"])
    ):
        raise ConfigError("Expected a step array in the Harbor ATIF trajectory")
    provider_record = _provider_usage(provider_usage) if provider_usage is not None else None
    agent = _object(trace.get("agent"))
    evidence = replay_evidence
    harness = _identifier(evidence.config.get("harness")) if evidence is not None else None
    instance_id = "harbor-agent"
    archive = RunArchive.create(data_root, experiment_id, [{"instance_id": instance_id, "harness": harness or "harbor"}])
    archive.transition("preparing")
    archive.write_json("config.resolved.json", {
        "mode": "harbor_trial_import", "harness": "harbor",
        **(evidence.config if evidence else {}),
    })
    archive.write_json("environment.json", {"source": "harbor_trial", **(discover() if runtime else {})})
    archive.write_json("inputs.json", {
        "trial_name": trial_name, "task_id": _identifier(trial.get("task_name")),
        "trial_result_sha256": trial_hash, "atif_sha256": trace_hash,
        "atif_schema": _identifier(trace.get("schema_version")),
        "agent": _identifier(agent.get("name")), "agent_version": _identifier(agent.get("version")),
        "model": _identifier(agent.get("model_name")), "session_id": _identifier(trace.get("session_id")),
        **(evidence.inputs if evidence else {}),
    })
    archive.transition("finalizing")
    event_path = f"instances/{instance_id}/events.jsonl"
    usage_path = f"instances/{instance_id}/model-usage.jsonl"
    total_tools = 0
    total_observations = 0
    usage_steps = 0
    steps = trace.get("steps", [])
    with archive.jsonl(event_path) as event, archive.jsonl(usage_path) as usage:
        for index, step in enumerate(steps):
            step_id = step.get("step_id")
            base = {
                "schema_version": 1, "run_id": archive.run_id, "instance_id": instance_id,
                "source": "harbor_atif", "source_ref": f"/steps/{index}",
                "step_id": step_id if type(step_id) is int else None,
                "origin_utc": _utc_timestamp(step.get("timestamp")),
                "actor": _identifier(step.get("source")),
            }
            event({**base, "kind": "atif.step"})
            calls = step.get("tool_calls") or []
            for tool in calls if isinstance(calls, list) else ():
                if not isinstance(tool, dict):
                    continue
                event({
                    **base, "kind": "tool.called", "tool_call_id": _identifier(tool.get("tool_call_id")),
                    "tool_name": _identifier(tool.get("function_name")),
                })
                total_tools += 1
            observations = _object(step.get("observation")).get("results") or []
            for observation in observations if isinstance(observations, list) else ():
                if not isinstance(observation, dict):
                    continue
                event({
                    **base, "kind": "tool.observed", "tool_call_id": _identifier(observation.get("source_call_id")),
                })
                total_observations += 1
            tokens = _tokens(_object(step.get("metrics")))
            if tokens:
                usage({**base, "scope": "step", "tokens": tokens})
                usage_steps += 1
        totals = _tokens(_object(trace.get("final_metrics")), prefix="total_")
        if totals:
            usage({
                "schema_version": 1, "run_id": archive.run_id, "instance_id": instance_id,
                "source": "harbor_atif", "source_ref": "/final_metrics", "scope": "trial", "tokens": totals,
            })

    exception = _identifier(_object(trial.get("exception_info")).get("exception_type"))
    rewards = _object(_object(trial.get("verifier_result")).get("rewards"))
    reward = rewards.get("reward")
    if type(reward) not in (float, int) or (type(reward) is float and not math.isfinite(reward)):
        reward = None
    finish = _utc_timestamp(trial.get("finished_at"))
    if exception == "AgentTimeoutError":
        execution = "timeout"
    else:
        execution = "exited_error" if exception else ("completed" if finish else "interrupted")
    validation = "not_run" if reward is None else ("passed" if reward == 1 else "failed")
    coverage = {
        "trace": "metadata" if trace_hash else "unavailable", "runtime_samples": "unavailable",
        "token_usage": bool(usage_steps or totals),
    }
    runtime_files, runtime_coverage, runtime_summary = (
        _archive_runtime(archive, runtime, instance_id) if runtime is not None else ([], {}, {})
    )
    if runtime is not None:
        host_files, host_coverage, host_summary = _archive_host(archive, runtime, instance_id)
        runtime_files.extend(host_files)
        runtime_coverage.update(host_coverage)
        runtime_summary.update(host_summary)
    requested_cpu = _object(evidence.config.get("resources")).get("cpu_millis") if evidence else None
    coverage.update(runtime_coverage)
    replay_status = "not_applicable"
    fixture_matched = offline_fixture is not None and (
        offline_fixture["matched"] == offline_fixture["expected"] and offline_fixture["rejected"] == 0
    )
    if offline_fixture is not None:
        replay_status = "matched" if fixture_matched else "mismatch"
    if evidence is not None:
        if evidence.receipt is not None:
            replay_status = evidence.receipt["status"]
            if replay_status == "mismatch" and execution != "timeout":
                execution = "replay_failed"
        if trace_hash is not None:
            coverage["trace"] = "native"
    result = {
        "execution_status": execution, "validation_status": validation,
        "collection_status": "partial" if (
            runtime_coverage.get("runtime_samples") == "limits_only"
            or runtime_coverage.get("periodic_sampling") or runtime_coverage.get("host_sample_count")
        ) else "not_started",
        "replay_status": replay_status,
        "launched": bool(steps or trial.get("agent_execution")),
        "flags": {
            "measurement_eligible": False, "harbor_import": True,
            "synthetic_model": offline_fixture is not None,
            **({"cpu_quota_verified": runtime_summary.get("observed_cpu_millis") == requested_cpu}
               if requested_cpu is not None else {}),
            **({"warmup": evidence.config["batch"]["warmup"]} if evidence and "batch" in evidence.config else {}),
        },
        "timing": {
            "started_utc": _utc_timestamp(trial.get("started_at")), "finished_utc": finish,
            "agent_started_utc": _utc_timestamp(_object(trial.get("agent_execution")).get("started_at")),
            "agent_finished_utc": _utc_timestamp(_object(trial.get("agent_execution")).get("finished_at")),
            "harbor_trial_wall_ns": _duration(trial),
            **{f"harbor_{stage}_wall_ns": _duration(_object(trial.get(stage)))
               for stage in ("environment_setup", "agent_setup", "agent_execution", "verifier")},
        },
        "coverage": coverage, "errors": [exception] if exception else [],
        "summary": {
            "reward": reward, "steps": len(steps), "tool_calls": total_tools,
            "tool_observations": total_observations, "usage_steps": usage_steps, "atif_final_tokens": totals,
            **runtime_summary,
        },
    }
    archive.write_json("result.json", result)
    artifacts = [
        "config.resolved.json", "environment.json", "inputs.json", "result.json", event_path, usage_path,
        *runtime_files,
    ]
    if provider_record is not None:
        archive.write_json("provider-usage.json", provider_record)
        artifacts.append("provider-usage.json")
    if offline_fixture is not None:
        archive.write_json("offline-fixture.json", offline_fixture)
        artifacts.append("offline-fixture.json")
    if evidence is not None:
        if evidence.receipt is not None:
            archive.write_json("replay/receipt.json", evidence.receipt)
            artifacts.append("replay/receipt.json")
        for name, content in evidence.files.items():
            archive.write_bytes(name, content)
            artifacts.append(name)
        if trace_hash is not None:
            name = f"instances/{instance_id}/native-atif.json"
            archive.write_bytes(name, path.read_bytes())
            artifacts.append(name)
    archive.seal(tuple(artifacts), coverage)
    return {"reference": archive.reference, "archive": str(archive.path), "result": result}
