"""Read verified archives and summarize runs without calling a model."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from statistics import median, quantiles
from typing import Any

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError, validate_id


_METRICS = (
    "task_wall_ns", "instance_cpu_usage_usec", "instance_cpu_sample_delta_usec", "instance_memory_sample_max_bytes",
    "observed_cpu_millis", "instance_cpu_throttled_delta_usec", "instance_cpu_throttled_events_delta",
    "instance_cpu_pressure_some_delta_usec",
    "process_count_sample_max", "thread_count_sample_max", "collector_cpu_ns",
    "collector_peak_rss_bytes", "sample_data_bytes", "reward", "atif_prompt_tokens", "atif_completion_tokens",
    "provider_prompt_tokens", "provider_completion_tokens", "provider_total_tokens",
    "model_service_wall_sum_ms", "model_service_wall_union_ms",
    "harbor_trial_wall_ns", "harbor_environment_setup_wall_ns", "harbor_agent_setup_wall_ns",
    "harbor_agent_execution_wall_ns", "harbor_verifier_wall_ns", "host_process_cpu_observed_usec",
    "host_process_rss_sum_sample_max_bytes", "host_process_count_sample_max", "host_thread_count_sample_max",
)
_VARIABLES = {
    "task_id", "harness_id", "model", "mode", "cpu_millis", "memory_mib",
    "swap_mib", "pids_max", "sample_interval_ms", "collection_profile",
}


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _archive_rows(root: Path, experiment: str) -> tuple[list[dict[str, Any]], list[str]]:
    validate_id(experiment, "experiment_id")
    location = root.resolve() / experiment
    if not location.is_dir():
        raise ConfigError(f"Experiment directory not found: {experiment}")
    runs, skipped = [], []
    for path in sorted(location.iterdir()):
        if not (path / "manifest.json").is_file():
            continue
        archive = RunArchive.open(root, f"{experiment}/{path.name}")
        info = archive.inspect()
        manifest = info["manifest"]
        if manifest["lifecycle"] != "sealed":
            skipped.append(archive.reference)
            continue
        archive.verify()
        result = info["result"]
        config = archive._read_json("config.resolved.json")
        inputs = archive._read_json("inputs.json")
        environment = archive._read_json("environment.json")
        resources = _object(config.get("resources"))
        flags = _object(result.get("flags"))
        instances = manifest.get("instances") or []
        timing = _object(result.get("timing"))
        summary = _object(result.get("summary"))
        conditions = {
            "task_id": inputs.get("task_id") or config.get("task_id"),
            "harness_id": inputs.get("agent") or [instance.get("harness") for instance in instances],
            "model": inputs.get("model") or config.get("model"),
            "mode": config.get("mode"),
            "environment": environment.get("system") or environment.get("source"),
            "kernel": environment.get("release"),
            "docker_daemon": _object(environment.get("docker")).get("daemon_id"),
            "image": _object(inputs.get("resolved_image")).get("id"),
            "task_files_sha256": inputs.get("task_files_sha256"),
            "fixture_sha256": inputs.get("fixture_sha256"),
            "runtime_window": _object(result.get("coverage")).get("runtime_samples"),
            "host_scope": _object(result.get("coverage")).get("host_scope"),
            "synthetic_model": flags.get("synthetic_model", False),
            "measurement_eligible": flags.get("measurement_eligible") is True,
            "warmup": flags.get("warmup") is True,
            "collection_profile": _object(config.get("collection")).get("profile"),
            "sample_interval_ms": _object(config.get("collection")).get("interval_ms")
            or _object(result.get("coverage")).get("sample_interval_ms"),
            **{name: resources.get(name) for name in ("cpu_millis", "memory_mib", "swap_mib", "pids_max")},
        }
        metrics = {name: timing.get(name, summary.get(name)) for name in _METRICS}
        atif = _object(summary.get("atif_final_tokens"))
        metrics["atif_prompt_tokens"] = atif.get("prompt_tokens")
        metrics["atif_completion_tokens"] = atif.get("completion_tokens")
        if "provider-usage.json" in manifest["artifacts"]:
            provider = archive._read_json("provider-usage.json")
            attempts = provider.get("attempts", [])
            provider_timing = _object(provider.get("timing"))
            for name in ("model_service_wall_sum_ms", "model_service_wall_union_ms"):
                metrics[name] = provider_timing.get(name)
            for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
                values = [
                    _object(attempt.get("usage")).get(field)
                    if field != "total_tokens" else attempt.get(field)
                    for attempt in attempts
                ]
                if values and all(type(value) is int and value >= 0 for value in values):
                    metrics[f"provider_{field}"] = sum(values)
        runs.append({
            "reference": archive.reference, "archive": archive, "conditions": conditions, "result": result,
            "metrics": metrics, "instances": instances, "artifacts": manifest["artifacts"],
        })
    return runs, skipped


def _report_dir(output: Path, rows: list[dict[str, Any]]) -> Path:
    output = output.resolve()
    if any(output.is_relative_to(row["archive"].path) for row in rows):
        raise ConfigError("Reports must be outside sealed run directories")
    output.mkdir(parents=True, exist_ok=True)
    return output


def _metric_summary(rows: list[dict[str, Any]], metric: str) -> dict[str, Any]:
    samples = []
    for row in rows:
        value = row["metrics"][metric]
        if type(value) in (int, float) and (type(value) is int or math.isfinite(value)):
            samples.append({"run": row["reference"], "value": value})
    values = [sample["value"] for sample in samples]
    stats = {
        "count": len(values), "samples": samples, "median": median(values) if values else None,
        "minimum": min(values, default=None), "maximum": max(values, default=None),
        "iqr": None, "p95": None, "p99": None,
    }
    if len(values) >= 4:
        q1, _, q3 = quantiles(values, n=4, method="inclusive")
        stats["iqr"] = q3 - q1
    if len(values) >= 20:
        stats["p95"] = quantiles(values, n=20, method="inclusive")[18]
    if len(values) >= 100:
        stats["p99"] = quantiles(values, n=100, method="inclusive")[98]
    return stats


def compare(root: Path, experiment: str, vary: list[str], output: Path) -> dict[str, Any]:
    unknown = set(vary) - _VARIABLES
    if unknown:
        raise ConfigError("Unsupported comparison variable: " + ", ".join(sorted(unknown)))
    rows, skipped = _archive_rows(root, experiment)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        fixed = {key: value for key, value in row["conditions"].items() if key not in vary}
        variant = {key: row["conditions"][key] for key in vary}
        groups.setdefault((_json(fixed), _json(variant)), []).append(row)
    report = []
    for (fixed, variant), members in sorted(groups.items()):
        launched = sum(row["result"].get("launched") is True for row in members)
        passed = sum(
            row["result"].get("launched") is True and row["result"].get("validation_status") == "passed"
            for row in members
        )
        report.append({
            "fixed": json.loads(fixed), "variant": json.loads(variant),
            "runs": [row["reference"] for row in members], "attempts": len(members),
            "launched": launched, "task_passed": passed,
            "task_pass_rate": passed / launched if launched else None,
            "completed": sum(row["result"].get("execution_status") == "completed" for row in members),
            "metrics": {metric: _metric_summary(members, metric) for metric in _METRICS},
        })
    output = _report_dir(output, rows)
    result = {
        "experiment": experiment, "vary": vary, "groups": report, "unsealed_skipped": skipped,
        "quantile_method": "inclusive",
    }
    (output / "comparison.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown = [
        f"# {experiment}", "",
        f"封存运行数 {len(rows)}，未封存 {len(skipped)}，分组 {len(report)}。",
        "固定条件不同的组应分别解读。空值表示来源无数据，合成样本保留自己的测量资格标记。", "",
    ]
    with (output / "summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("group", "fixed", "variant", "attempts", "launched", "task_passed", "completed", *_METRICS))
        for index, group in enumerate(report, start=1):
            writer.writerow((
                index, _json(group["fixed"]), _json(group["variant"]), group["attempts"], group["launched"],
                group["task_passed"], group["completed"], *(group["metrics"][name]["median"] for name in _METRICS),
            ))
            markdown.extend((
                f"## 组 {index}", "", f"- 固定条件 `{_json(group['fixed'])}`",
                f"- 对照变量 `{_json(group['variant'])}`",
                f"- 任务通过 {group['task_passed']}/{group['launched']}，正常结束 {group['completed']}/{group['attempts']}",
                f"- 运行 ID {', '.join(group['runs'])}", "",
                "| 指标 | 样本 | 中位数 | 最小值 | 最大值 |", "| --- | ---: | ---: | ---: | ---: |",
                *(f"| {name} | {row['count']} | {row['median']} | {row['minimum']} | {row['maximum']} |"
                  for name, row in group["metrics"].items() if row["count"] > 0),
                "",
            ))
    (output / "report.md").write_text("\n".join(markdown) + "\n", encoding="utf-8")
    return result


def export(root: Path, experiment: str, output: Path) -> dict[str, Any]:
    rows, skipped = _archive_rows(root, experiment)
    output = _report_dir(output, rows)
    files = {
        "metrics.csv": "resource-samples.jsonl", "events.csv": "events.jsonl", "usage.csv": "model-usage.jsonl",
    }
    for csv_name, artifact in files.items():
        with (output / csv_name).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("run", "source", "line", "record_json"))
            for row in rows:
                for name in row["artifacts"]:
                    if name.rsplit("/", 1)[-1] == artifact:
                        with row["archive"]._file(name).open(encoding="utf-8") as source:
                            for number, line in enumerate(source, start=1):
                                writer.writerow((row["reference"], name, number, _json(json.loads(line))))
                if csv_name == "usage.csv" and "provider-usage.json" in row["artifacts"]:
                    data = row["archive"]._read_json("provider-usage.json")
                    for number, attempt in enumerate(data.get("attempts", []), start=1):
                        writer.writerow((row["reference"], "provider-usage.json", number, _json(attempt)))
    with (output / "runs.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("run", "execution", "validation", "collection", "conditions", "summary"))
        for row in rows:
            result = row["result"]
            writer.writerow((
                row["reference"], result["execution_status"], result["validation_status"],
                result.get("collection_status"), _json(row["conditions"]), _json(row["metrics"]),
            ))
    with (output / "instances.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("run", "instance_id", "harness"))
        for row in rows:
            for instance in row["instances"]:
                writer.writerow((row["reference"], instance.get("instance_id"), instance.get("harness")))
    return {"experiment": experiment, "runs": len(rows), "unsealed_skipped": skipped}
