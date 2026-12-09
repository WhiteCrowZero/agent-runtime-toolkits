"""Plan and execute reproducible calibration and offline replay matrices."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tomllib
from typing import Any
from uuid import uuid4

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive, _replace_bytes
from agent_runtime_toolkits.calibration_runner import CASES, run_calibration
from agent_runtime_toolkits.collectors.harbor_runtime import COLLECTION_INTERVALS
from agent_runtime_toolkits.config import ConfigError, ExperimentConfig, load_config, validate_id
from agent_runtime_toolkits.replay.wiremock import run_wiremock_trial


@dataclass(frozen=True, slots=True)
class Batch:
    plan: dict[str, Any]
    configs: tuple[ExperimentConfig, ...]


def _encode(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def load_batch(path: Path, data_root: Path = Path("runs")) -> Batch:
    try:
        with path.open("rb") as source:
            raw = tomllib.load(source)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Cannot read matrix {path}: {exc}") from exc
    fields = {"schema_version", "warmups", "repetitions", "order"}
    contents = raw.keys() & {"configs", "recordings"}
    if fields - raw.keys() or raw.keys() - fields - contents - {"experiment_id"} or len(contents) != 1:
        raise ConfigError("Matrix needs schema_version, warmups, repetitions, order and either configs or recordings")
    if type(raw["schema_version"]) is not int or raw["schema_version"] != 1:
        raise ConfigError("Unsupported matrix schema_version")
    experiment = raw.get("experiment_id")
    kind = next(iter(contents))
    items = raw[kind]
    if not isinstance(items, list) or not items:
        raise ConfigError(f"Matrix {kind} must be a non-empty list")
    configs = ()
    if kind == "configs":
        if any(not isinstance(item, str) or not item for item in items):
            raise ConfigError("Matrix config entries must be paths")
        base = path.resolve().parent
        if any(Path(item).is_absolute() or Path(item).drive for item in items):
            raise ConfigError("Matrix config paths must be relative to the matrix")
        configs = tuple(load_config(Path(base, item)) for item in items)
        for config in configs:
            if config.task_id not in CASES:
                raise ConfigError(f"No local calibration task named {config.task_id!r}")
        if experiment is None:
            groups = {config.experiment_id for config in configs}
            if len(groups) != 1:
                raise ConfigError("A matrix with multiple experiment IDs needs its own experiment_id")
            experiment = next(iter(groups))
        cells = [{
            "cell": cell, "config": item, "config_sha256": hashlib.sha256(_encode(config.to_dict())).hexdigest(),
        } for cell, (item, config) in enumerate(zip(items, configs), start=1)]
    else:
        if experiment is None:
            raise ConfigError("A replay matrix needs an experiment_id")
        cells = []
        for cell, item in enumerate(items, 1):
            override = {}
            if isinstance(item, str):
                ref = item
            elif isinstance(item, dict) and "reference" in item and not item.keys() - {
                "reference", "cpu_millis", "collection_profile",
            }:
                ref = item["reference"]
                if "cpu_millis" in item:
                    quota = item["cpu_millis"]
                    if type(quota) is not int or quota <= 0:
                        raise ConfigError("Replay matrix cpu_millis must be a positive integer")
                    override["cpu_millis"] = quota
                if "collection_profile" in item:
                    profile = item["collection_profile"]
                    if not isinstance(profile, str) or profile not in COLLECTION_INTERVALS:
                        raise ConfigError("Unknown replay matrix collection_profile")
                    override["collection_profile"] = profile
            else:
                raise ConfigError("Replay entries need a reference or a reference table with optional overrides")
            if not isinstance(ref, str) or not ref:
                raise ConfigError("Replay matrix reference must be a non-empty string")
            archive = RunArchive.open(data_root, ref)
            archive.verify()
            receipt = archive._read_json("replay/receipt.json")
            if receipt.get("engine") != "WireMock" or receipt.get("status") != "recorded":
                raise ConfigError(f"The input lacks a complete WireMock recording: {ref}")
            inputs = archive._read_json("inputs.json")
            cells.append({
                "cell": cell, "recording": ref, "harness": inputs["agent"], "task_id": inputs["task_id"],
                "recording_manifest_sha256": hashlib.sha256(archive._file("manifest.json").read_bytes()).hexdigest(),
                **override,
            })
    validate_id(experiment, "experiment_id")
    warmups, repetitions, order = (raw[key] for key in ("warmups", "repetitions", "order"))
    if type(warmups) is not int or warmups < 0 or type(repetitions) is not int or repetitions < 1:
        raise ConfigError("Warmups must be nonnegative and repetitions must be positive")
    if order not in ("round_robin", "by_cell"):
        raise ConfigError("Matrix order must be round_robin or by_cell")
    rounds = range(1, warmups + repetitions + 1)
    pairs = ((cell, round_no) for round_no in rounds for cell in cells) if order == "round_robin" else (
        (cell, round_no) for cell in cells for round_no in rounds
    )
    plan = {
        "schema_version": 1, "experiment_id": experiment, "order": order,
        "warmups": warmups, "repetitions": repetitions, "cells": cells,
        "attempts": [{
            **cell, "seq": index, "round": round_no, "warmup": round_no <= warmups,
        } for index, (cell, round_no) in enumerate(pairs, start=1)],
    }
    return Batch({**plan, "plan_sha256": hashlib.sha256(_encode(plan)).hexdigest()}, configs)


def run_batch(batch: Batch, data_root: Path, benchmark_root: Path, image: str) -> tuple[dict[str, Any], int]:
    root, benchmarks = data_root.resolve(), benchmark_root.resolve()
    plan = batch.plan
    if not batch.configs and sys.platform != "linux":
        raise ConfigError("Run a Harbor replay matrix in Linux or WSL2")
    batch_id = f"{datetime.now(timezone.utc):%Y%m%dt%H%M%Sz}-{uuid4().hex}"
    directory = root / plan["experiment_id"] / "batches" / batch_id
    directory.mkdir(parents=True, exist_ok=False)
    _replace_bytes(directory / "plan.json", _encode(plan))
    for index, config in enumerate(batch.configs, start=1):
        _replace_bytes(directory / "configs" / f"{index}.json", _encode(config.to_dict()))
    stopped = None
    exit_code = 0
    statuses = {"attempted": 0, "passed": 0, "failed": 0, "not_launched": 0}
    with (directory / "attempts.jsonl").open("x", encoding="utf-8") as journal:
        for planned in plan["attempts"]:
            row = {**planned, "plan_sha256": plan["plan_sha256"]}
            if stopped:
                row.update(status="not_launched", reason=stopped)
                statuses["not_launched"] += 1
            else:
                statuses["attempted"] += 1
                try:
                    context = {**row, "batch_id": batch_id, "experiment_id": plan["experiment_id"]}
                    if batch.configs:
                        outcome = run_calibration(
                            batch.configs[planned["cell"] - 1], root, benchmarks, image, batch_context=context,
                        )
                    else:
                        archive = RunArchive.open(root, planned["recording"])
                        digest = hashlib.sha256(archive._file("manifest.json").read_bytes()).hexdigest()
                        if digest != planned["recording_manifest_sha256"]:
                            raise ConfigError(f"The recording changed since matrix planning: {archive.reference}")
                        outcome = run_wiremock_trial(
                            root, recording=archive.reference, batch_context=context, cpu_millis=planned.get("cpu_millis"),
                            collection_profile=planned.get("collection_profile", "basic"),
                        )
                except ConfigError as exc:
                    row.update(status="environment_error", error=str(exc))
                    stopped, exit_code = "environment_error", 3
                except (ArchiveError, OSError) as exc:
                    row.update(status="archive_error", error=str(exc))
                    stopped, exit_code = "archive_error", 4
                else:
                    result = outcome["result"]
                    row.update(reference=outcome["reference"], launched=result["launched"],
                               execution_status=result["execution_status"], validation_status=result["validation_status"])
                    if not batch.configs:
                        row["replay_status"] = result["replay_status"]
                    if result["execution_status"] in ("not_started", "launch_error") or not result["flags"].get("cpu_quota_verified", True):
                        row["status"] = "environment_error"
                        stopped, exit_code = "environment_error", 3
                    elif result["execution_status"] == "completed" and result["validation_status"] == "passed" and not result["errors"]:
                        row["status"] = "passed"
                        statuses["passed"] += 1
                    else:
                        row["status"] = "failed"
                        exit_code = max(exit_code, 1)
                        if result["execution_status"] == "cancelled":
                            stopped = "cancelled"
                if row["status"] != "passed":
                    statuses["failed"] += 1
            journal.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            journal.flush()
    result = {
        "batch_id": batch_id, "path": str(directory), "plan_sha256": plan["plan_sha256"],
        "exit_code": exit_code, **statuses,
    }
    _replace_bytes(directory / "result.json", _encode(result))
    return result, exit_code
