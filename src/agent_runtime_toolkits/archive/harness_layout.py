"""Package stopped external Harness collectors, without changing their live protocol."""

import json
import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.collectors.attribution import memory_windows
from agent_runtime_toolkits.collectors.context_links import context_report
from agent_runtime_toolkits.collectors.lifecycle import MemorySeries, lifecycle
from agent_runtime_toolkits.collectors.tools import tool_pipeline
from agent_runtime_toolkits.collectors.ebpf import validate_event
from agent_runtime_toolkits.collectors.light import summarize_light
from agent_runtime_toolkits.collectors.scope import settings
from agent_runtime_toolkits.collectors.quality import SampleQuality, complete_memory, trace_quality
from agent_runtime_toolkits.config import validate_id

VERSION = 5
_FILES = {
    "container.json": "container.json",
    "host-samples.jsonl": "host-samples.jsonl",
    "samples.raw.jsonl": "container-samples.jsonl",
    "sampler-receipt.json": "sampler-receipt.json",
}
_SNAPSHOT = re.compile(r"([0-9a-f]{32})\.json")
_CALLS = "trace/tool-calls.jsonl"
_SNAPSHOTS = "resources/tool-snapshots.jsonl"
_UNBOUND = dict(boundary=None, tool_event_id=None, tool_call_id=None, turn_id=None, request_id=None)
_DETAILS = {
    "model-requests.jsonl": "model_request",
    "context-snapshots.jsonl": "context_measure",
    "tool-calls.jsonl": "tool_execute",
}


def _rows(path):
    if path.is_symlink():
        raise ArchiveError(f"Measurement stream is a symbolic link: {path.name}")
    with path.open("rb") as stream:
        for line in stream:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ArchiveError(f"Invalid JSONL object in {path.name}")
            yield row


def _write(stream, row):
    stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")


def verify_trace(folder: Path) -> None:
    """Each measured interval must have exactly one matching detail row."""
    trace = folder / "trace"
    events = {}
    for seq, row in enumerate(_rows(trace / "events.jsonl"), 1):
        if "common_phase" in row and (row["seq"] != seq or row["run_id"] != folder.parents[1].name
                                      or row["instance_id"] != folder.name):
            raise ArchiveError("Invalid event identity")
        key = row["event_id"]
        if key in events:
            raise ArchiveError("Duplicate timeline event ID")
        events[key] = row
    for name, phase in _DETAILS.items():
        expected = {key for key, row in events.items() if row["phase"] == phase}
        for seq, detail in enumerate(_rows(trace / name), 1):
            if "seq" in detail and detail["seq"] != seq:
                raise ArchiveError("Invalid detail sequence")
            key = detail["event_id"]
            if key not in expected or any(detail.get(k) != events[key].get(k)
                                          for k in ("run_id", "instance_id", "turn_id", "request_id", "tool_call_id")):
                raise ArchiveError(f"Invalid timeline reference in {name}")
            expected.remove(key)
            for field, target in (("dispatch_event_id", "tool_dispatch"), ("docker_exec_id", "docker_exec"),
                                  ("observation_event_id", "format_observations")):
                if field in detail and events.get(detail[field], {}).get("phase") != target:
                    raise ArchiveError(f"Invalid {field} in {name}")
            if "docker_exec_id" in detail and events[detail["docker_exec_id"]].get("parent_event_id") != key:
                raise ArchiveError("Docker execution belongs to another tool call")
            if "docker_exec_ids" in detail:
                ids = detail["docker_exec_ids"]
                if (not isinstance(ids, list) or "docker_exec_id" in detail or len(set(ids)) != len(ids)
                        or len(ids) != detail.get("docker_exec_expected")
                        or any(events.get(i, {}).get("phase") != "docker_exec"
                               or events[i].get("parent_event_id") != key for i in ids)):
                    raise ArchiveError(f"Invalid docker_exec_ids in {name}")
        if expected:
            raise ArchiveError(f"Missing detail rows in {name}")


def _verify_fields(group, expected):
    if type(expected) is not int or expected < 0 or group["expected"] != expected:
        raise ArchiveError("Invalid observation denominator")
    for field in group["fields"].values():
        counts = [field["valid"], *field["missing"].values()]
        if any(type(n) is not int or n < 0 for n in counts) or sum(counts) != expected:
            raise ArchiveError("Invalid field coverage")


def verify_ebpf(folder, report):
    if not report or report.get("status") != "complete":
        return
    path = folder / "resources/ebpf.jsonl"
    counts = Counter()
    for row in _rows(path):
        validate_event(row)
        counts[row["kind"]] += 1
    if (report["lost"] or report["rows"] != counts.total() or report["counts"] != dict(counts)
            or report["written_bytes"] != path.stat().st_size
            or report["window_end_ns"] < report["window_start_ns"]):
        raise ArchiveError("Invalid eBPF receipt")


def verify_group(group, role, requested, scope):
    if (group["role"] != role or group["scope"] != scope or group["requested"] != requested
            or group["exit_code"] != 0 or "cleanup_errno" in group or "error" in group):
        raise ArchiveError(f"Invalid {role} accounting")
    if scope == "root_pid":
        if requested is not None or group["verified"]:
            raise ArchiveError("Unexpected delegation for root PID diagnostics")
        return
    path = Path(group["path"])
    start, end = group["start"], group["end"]
    if (not requested or not group["verified"] or str(path.parent) != requested["parent"]
            or not path.name.startswith(f"art-{role}-")
            or any(group["effective"].get(k) != v for k, v in settings(requested).items())
            or not start["t_mono_ns"] <= group["joined_mono_ns"] <= end["t_mono_ns"]
            or min(start["memory.current"], end["memory.current"]) < 0
            or not 0 <= start["cpu.stat"]["usage_usec"] <= end["cpu.stat"]["usage_usec"]
            or group["oom_kill"] != end.get("memory.events", {}).get("oom_kill")):
        raise ArchiveError(f"Invalid {role} cgroup evidence")


def verify_collection(folder, run_id, coverage):
    """Check shared windows and per-source counts for complete serial collections."""
    root = folder.parents[1]
    report = coverage["collection"]
    config = json.loads((root / "config.resolved.json").read_bytes())
    scope = config["scope"]
    if scope not in ("root_pid", "cgroup_v2") or (scope == "root_pid" and config["mode"] != "fixed_sse"):
        raise ArchiveError("Invalid resource scope")
    for role in ("harness", "workload"):
        verify_group(coverage[role + "_resources"], role, config[role + "_cgroup"], scope)
    if config["harness_cgroup"] != config["workload_cgroup"]:
        raise ArchiveError("Mismatched delegation")
    if report["missing"] or not set(report["required"]) <= set(report["available"]):
        raise ArchiveError("Complete run lacks required collectors")
    files = {"system": root / "system.jsonl", "host": folder / "resources/host-samples.jsonl",
             "workload_host": folder / "resources/workload-host-samples.jsonl"}
    receipts = {}
    for n, row in enumerate(_rows(root / "collector.jsonl"), 1):
        if row["seq"] != n or row["run_id"] != run_id or row["source"] in receipts:
            raise ArchiveError("Collector receipt identity mismatch")
        receipts[row["source"]] = row
    expected_sources = {"light", "workload"}
    if report["profile"] == "standard":
        expected_sources.update(("system", "host", "workload_host"))
    if (report["profile"] not in ("light", "standard") or report["profile"] != config["profile"]
            or set(receipts) != expected_sources or set(report["required"]) != expected_sources | {"plugin"}):
        raise ArchiveError("Wrong sources for Edge profile")
    trace = coverage["trace"]
    for group, count in (("tool", "tool_execution_count"), ("request", "model_request_count"),
                         ("context", "context_snapshot_count")):
        _verify_fields(trace["field_quality"][group], trace[count])
    details = folder / "trace"
    if trace["field_quality"] != trace_quality(_rows(details/"model-requests.jsonl"),
                                              _rows(details/"context-snapshots.jsonl"), _rows(details/"tool-calls.jsonl")):
        raise ArchiveError("Field coverage differs from trace details")
    if set(report["receipts"]) != set(receipts) or set(report["required"]) - {"plugin"} - receipts.keys():
        raise ArchiveError("Collector index mismatch")
    for name, seq in report["receipts"].items():
        if receipts[name]["seq"] != seq:
            raise ArchiveError("Invalid collector sequence")
        if name in ("light", "workload"):
            row = receipts[name]
            if row["interval_ms"] != config["collection_interval_ms"]:
                raise ArchiveError("Fast sample interval differs from configuration")
            actual = summarize_light(folder / f"resources/{name}.jsonl", row["window_start_ns"],
                                     row["window_end_ns"], row["interval_ms"])
            if (actual["coverage"] < .95 or actual["max_gap_ns"] > row["interval_ms"] * 3_000_000
                    or row["scope"] != scope or actual["scope_identity"][0] != scope
                    or any(row[k] != v for k, v in actual.items())):
                raise ArchiveError("Invalid light observations")
            continue
        receipt = receipts[name]
        if receipt["requested_interval_ms"] != max(2000, config["collection_interval_ms"]):
            raise ArchiveError("Invalid standard sample interval")
        if receipt["written_bytes"] != files[name].stat().st_size:
            raise ArchiveError("Detail file size mismatch")
        _verify_fields(receipt["sample_fields"], receipt["measured"])
        if name != "system":
            _verify_fields(receipt["process_fields"], receipt["process_fields"]["expected"])
        if receipt["coverage"] < .95 or not receipt["measured"]:
            raise ArchiveError("Incomplete sampling window")
        count = full = 0
        tree = name in ("host", "workload_host")
        actual = SampleQuality("host" if tree else name, False)
        if tree:
            side = "workload" if name == "workload_host" else "harness"
            if receipt["scope"] != side + "_host_process_tree":
                raise ArchiveError("Invalid process scope")
            fast = receipts["workload" if side == "workload" else "light"]
            if any(receipt[k] != fast[k] for k in ("window_start_ns", "window_end_ns")):
                raise ArchiveError("Mismatched process and accounting windows")
        for count, row in enumerate(_rows(files[name]), 1):
            if receipt["window_start_ns"] <= row["t_mono_ns"] <= receipt["window_end_ns"]:
                actual.observe(row)
                if tree:
                    full += sum(map(complete_memory, row["processes"]))
            if (name == "system" and (row["run_id"] != run_id or row["seq"] != count)
                    or tree and (row["instance_id"] != folder.name or row["scope"] != receipt["scope"])):
                raise ArchiveError("Invalid sample identity")
        if tree:
            key = "host" if name == "host" else "workload"
            if not full or full != trace[key + "_full_memory_observations"]:
                raise ArchiveError("Invalid process memory coverage")
        if any(receipt[k] != v for k, v in actual.report().items()):
            raise ArchiveError("Field coverage differs from measured samples")
        if count != receipt["samples"]:
            raise ArchiveError("Unexpected sample count")
    if "lifecycle" in trace:
        verify_analysis(folder, trace)


def verify_analysis(folder, trace):
    """Recompute offline joins from persisted, redacted evidence only."""
    meta = json.loads((folder.parents[1] / "manifest.json").read_bytes())
    series = MemorySeries()
    for name in ("light.jsonl", "host-samples.jsonl"):
        path = folder / "resources" / name
        if path.is_file():
            series = MemorySeries.load(path, meta["clock_anchor"]["t_mono_ns"])
            break
    directory = folder / "trace"
    events = list(_rows(directory / "events.jsonl"))
    calls = list(_rows(directory / "tool-calls.jsonl"))
    contexts = list(_rows(directory / "context-snapshots.jsonl"))
    if lifecycle(events + memory_windows(events), series) != trace["lifecycle"]:
        raise ArchiveError("Lifecycle differs from observed samples")
    for key, name, expected in (
        ("tool_pipeline", "tool-pipeline.json", tool_pipeline(events, series, calls)),
        ("context_memory", "context-memory.json", context_report(events, series, contexts, calls)),
    ):
        if key not in trace:
            continue
        if json.loads((directory / name).read_bytes()) != expected or any(
                expected.get(k) != v for k, v in trace[key].items()):
            raise ArchiveError(f"Invalid derived report: {name}")


def _links(calls):
    links = {}
    if calls.is_file():
        for call in _rows(calls):
            for side in ("before", "after"):
                key = call.get(f"{side}_snapshot_id")
                if key is None:
                    continue
                if key in links:
                    raise ArchiveError("Duplicate tool snapshot reference")
                links[key] = dict(boundary=side, tool_event_id=call["event_id"], tool_call_id=call.get("tool_call_id"),
                                  turn_id=call.get("turn_id"), request_id=call.get("request_id"))
    return links


def verify_snapshots(folder: Path, run_id: str, originals: Path | None = None,
                     staged: Path | None = None) -> int:
    """Check the joins. During finalization also compare each complete raw payload."""
    links = _links(folder / _CALLS)
    seen = set()
    previous = None
    for seq, row in enumerate(_rows(staged or folder / _SNAPSHOTS), 1):
        key = row.get("snapshot_id")
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key) or key in seen:
            raise ArchiveError("Invalid or duplicate tool snapshot ID")
        seen.add(key)
        expected = links.pop(key, _UNBOUND)
        snapshot = row.get("snapshot")
        if not isinstance(snapshot, dict) or type(snapshot.get("t_mono_ns")) is not int:
            raise ArchiveError("Invalid tool snapshot payload")
        stamp = (snapshot["t_mono_ns"], key)
        if previous and stamp < previous:
            raise ArchiveError("Tool snapshots out of order")
        previous = stamp
        if (row.get("seq") != seq or row.get("run_id") != run_id or row.get("instance_id") != folder.name
                or any(row.get(k) != v for k, v in expected.items())):
            raise ArchiveError("Tool snapshot metadata does not match its call")
        if originals is not None:
            original = json.loads((originals / f"{key}.json").read_bytes())
            if row["snapshot"] != original:
                raise ArchiveError("Tool snapshot payload changed while merging snapshots")
    if links or (originals is not None and seen != {p.stem for p in originals.glob("*.json")}):
        raise ArchiveError("Missing tool snapshots")
    return len(seen)


def finalize_resources(archive: RunArchive, instance: str) -> None:
    """Run only after collectors stop. Keep raw replies until the merged JSONL verifies."""
    manifest = archive._manifest()
    if manifest["lifecycle"] != "finalizing" or "harness_layout_version" in manifest:
        raise ArchiveError("Expected an unsealed Harness run in finalization")
    folder = archive._file(f"instances/{validate_id(instance, 'instance_id')}")
    verify_trace(folder)
    control = folder / "control"
    originals = control / "tool-snapshots"
    resources = folder / "resources"
    resources.mkdir(exist_ok=True)
    for name, dest in _FILES.items():
        path = control / name
        if path.is_file():
            path.rename(resources / dest)

    links = _links(folder / _CALLS)
    snapshots = []
    for path in originals.glob("*.json"):
        if path.is_symlink() or not _SNAPSHOT.fullmatch(path.name):
            raise ArchiveError("Invalid tool snapshot filename")
        snapshot = json.loads(path.read_bytes())
        if not isinstance(snapshot, dict) or type(snapshot.get("t_mono_ns")) is not int:
            raise ArchiveError("Invalid tool snapshot")
        snapshots.append((snapshot["t_mono_ns"], path.stem))

    with TemporaryDirectory(dir=resources) as temp:
        staged = Path(temp) / "tool-snapshots.jsonl"
        with staged.open("x", encoding="utf-8") as stream:
            for seq, (_, key) in enumerate(sorted(snapshots), 1):
                snapshot = json.loads((originals / f"{key}.json").read_bytes())
                # A late reply can outlive the caller's wait. Do not infer its owner by proximity.
                _write(stream, {
                    "schema_version": 1, "run_id": archive.run_id, "instance_id": instance, "seq": seq,
                    "snapshot_id": key, **links.get(key, _UNBOUND), "snapshot": snapshot,
                })
        count = verify_snapshots(folder, archive.run_id, originals, staged)
        staged.rename(folder / _SNAPSHOTS)
    archive.write_json("manifest.json", {
        **manifest, "harness_layout_version": VERSION, "tool_snapshot_count": count,
    })

    for _, key in snapshots:
        (originals / f"{key}.json").unlink()
    for marker in ("sampler-ready", "stop-sampling"):
        path = control / marker
        if path.is_file() and not path.stat().st_size:
            path.unlink()
    # Preserve unexpected or interrupted writes for diagnosis.
    for directory in (originals / "pending", originals, control):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
