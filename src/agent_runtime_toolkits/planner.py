"""Resolve serial Harness workloads without starting a model or a container."""
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from agent_runtime_toolkits.config import ConfigError, validate_id
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.config import load_harness_config
from agent_runtime_toolkits.harnesses.model import load_model
from agent_runtime_toolkits.tasks import Task, bind_task, load_spec, read_task, resolve_task
from agent_runtime_toolkits.tasks.base import read_ids


def fingerprint(document: dict) -> str:
    payload = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(payload.encode()).hexdigest()


def missing_capabilities(task: Task) -> list[str]:
    adapter = get_adapter(task.config.harness_id)
    required = task.spec.requires if task.spec else ("docker", "shell")
    return sorted(set(required) - adapter.capabilities)


def plan_single(config_path: Path, **kwargs) -> Task:
    task = resolve_task(load_harness_config(config_path), **kwargs)
    if missing := missing_capabilities(task):
        raise ConfigError(f"Unsupported environment capabilities: {missing}")
    return task


def _relative(base: Path, value: str) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise ConfigError("Harness and task configs must be relative to the matrix")
    return base / value


def _workloads(base: Path, items: list, inputs: dict):
    for item in items:
        if (not isinstance(item, dict) or "config" not in item
                or item.keys() - {"config", "task_id", "task_list"} or {"task_id", "task_list"} <= item.keys()):
            raise ConfigError("Each task needs config and at most one of task_id or task_list")
        path = _relative(base, item["config"])
        spec = load_spec(path)
        inputs[item["config"]] = sha256(path.read_bytes()).hexdigest()
        ids = [item.get("task_id", spec["task_id"])]
        if "task_list" in item:
            listing = _relative(base, item["task_list"])
            ids = read_ids(listing)
            inputs[item["task_list"]] = sha256(listing.read_bytes()).hexdigest()
        for task_id in ids:
            validate_id(task_id, "task_id")
            try:
                public = read_task(path, spec, task_id)
            except ConfigError as exc:
                yield item["config"], spec, task_id, None, str(exc)
            else:
                yield item["config"], spec, task_id, public, None


def plan_tasks(path: Path, raw: dict):
    base = path.resolve().parent
    v2 = raw["schema_version"] == 2
    paths = raw["harness_configs"] if v2 else [raw["harness_config"]]
    if not isinstance(paths, list) or not paths:
        raise ConfigError("harness_configs must be a non-empty list")
    inputs = {}
    workloads = list(_workloads(base, raw["tasks"], inputs))
    tasks, cells, skipped = [], [], []
    for name in paths:
        config_path = _relative(base, name)
        config = load_harness_config(config_path)
        adapter = get_adapter(config.harness_id)
        route = {}
        if v2:
            inputs[name] = sha256(config_path.read_bytes()).hexdigest()
            route["streaming"] = adapter.streaming
            route["capabilities"] = dict(environment=sorted(adapter.capabilities),
                                         observes_model=adapter.observes_model, observes_tools=adapter.observes_tools)
            try:
                source = adapter.inspect_source(config.source_path)
                route["harness_version"] = source.version
                route["default_config_sha256"] = sha256(source.default_config.read_bytes()).hexdigest()
            except (ConfigError, OSError) as exc:
                route["source_error"] = str(exc)
            try:
                model, _ = load_model(config.project_root / ".env")
                route["model"] = asdict(model)
            except ConfigError:
                route["model_error"] = "Invalid or missing model configuration. Run harness check-config."
        for filename, spec, task_id, public, error in workloads:
            cell = {
                "cell": len(cells) + 1, "harness": config.harness_id, "harness_config": name,
                "task_config": filename, "dataset": spec["dataset"], "task_id": task_id,
                "model_step_limit": spec["model_step_limit"], "model_cost_limit": config.model_cost_limit,
                "task_timeout_s": spec["task_timeout_s"], **route,
            }
            task = None
            if error:
                cell["load_error"] = error
            else:
                task = bind_task(config, spec, public)
                if missing := missing_capabilities(task):
                    cell.pop("cell")
                    skipped.append({**cell, "missing_capabilities": missing})
                    continue
                cell["task_timeout_s"] = task.config.task_timeout_s
                if v2:
                    cell.update(resources=asdict(task.config.resources), budget_sources=task.budget_sources,
                                resource_scope="task_container", image=public.image,
                                input_sha256=fingerprint(task.inputs), submission_type=public.submission_type,
                                scorer=public.scorer, collection_profile=config.collection_profile,
                                observe_plugin=config.observe_plugin,
                                collection_interval_ms=config.collection_interval_ms)
            tasks.append(task)
            cells.append(cell)
    extra = {}
    if v2:
        extra = {"concurrency": 1, "skipped": skipped, "input_files": inputs,
                 "matrix_sha256": sha256(path.read_bytes()).hexdigest()}
    return cells, tuple(tasks), extra


def ordered_plan(raw: dict, experiment: str, cells: list, extra: dict):
    warmups, repetitions, order = (raw[key] for key in ("warmups", "repetitions", "order"))
    if type(warmups) is not int or warmups < 0 or type(repetitions) is not int or repetitions < 1:
        raise ConfigError("Warmups must be nonnegative and repetitions must be positive")
    if order not in ("round_robin", "by_cell"):
        raise ConfigError("Matrix order must be round_robin or by_cell")
    rounds = range(1, warmups + repetitions + 1)
    pairs = ((cell, n) for n in rounds for cell in cells) if order == "round_robin" else (
        (cell, n) for cell in cells for n in rounds
    )
    # Keep full configuration evidence once per v2 cell.
    references = ("cell", "harness", "dataset", "task_id", "load_error")
    def attempt(cell, seq, n):
        fields = {k: cell[k] for k in references if k in cell} if extra else cell
        return {**fields, "seq": seq, "round": n, "warmup": n <= warmups}

    plan = {
        "schema_version": raw["schema_version"], "experiment_id": validate_id(experiment, "experiment_id"),
        "order": order, "warmups": warmups, "repetitions": repetitions, "cells": cells,
        "attempts": [attempt(cell, index, n) for index, (cell, n) in enumerate(pairs, 1)],
        **extra,
    }
    if extra:
        plan["attempt_count"] = len(plan["attempts"])
        plan["plan_sha256"] = fingerprint(plan)
    return plan
