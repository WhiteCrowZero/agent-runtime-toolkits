"""External Harness collection lifecycle, independent of the workload and SDK."""

import json
import time
from pathlib import Path
from typing import Any

import psutil

from agent_runtime_toolkits.archive.harness_layout import finalize_resources
from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.collectors.boundaries import Recorder
from agent_runtime_toolkits.collectors.docker_exec import DockerExecMonitor
from agent_runtime_toolkits.collectors.ebpf import KernelMonitor
from agent_runtime_toolkits.collectors.harness_trace import collect_trace
from agent_runtime_toolkits.collectors.light import sample_light
from agent_runtime_toolkits.collectors.process_tree import sample_process_tree
from agent_runtime_toolkits.collectors.session import CollectionSession
from agent_runtime_toolkits.runtimes.docker import (
    DockerError,
    Image,
    container_state,
    docker,
    read_namespace,
    start_sampler,
)


def _wait_for_sampler(sampler: str, path: Path) -> None:
    deadline = time.monotonic() + 5
    inspect_at = time.monotonic() + 0.25
    while not path.is_file():
        now = time.monotonic()
        if now < inspect_at and now < deadline:
            time.sleep(0.01)
            continue
        if now >= deadline or not container_state(sampler).get("Running"):
            if path.is_file():
                return
            logs = docker("container", "logs", "--tail", "20", sampler, include_stderr=True)
            raise DockerError(f"Sampler did not publish {path.name}: {logs or 'no output in Docker logs'}")
        inspect_at = time.monotonic() + 0.5


_CORE_COUNTERS = ("cpu.stat", "memory.current", "memory.events", "pids.current")


def _has_cgroup_snapshot(snapshot: Any) -> bool:
    if not isinstance(snapshot, dict) or type(snapshot.get("t_mono_ns")) is not int:
        return False
    files = snapshot.get("files")
    cpu = files.get("cpu.stat") if isinstance(files, dict) else None
    return isinstance(cpu, dict) and cpu.get("availability") == "ok"


def _missing_counters(snapshot: dict):
    for key in _CORE_COUNTERS:
        entry = snapshot["files"].get(key)
        if (not isinstance(entry, dict) or entry.get("availability") != "ok"
                or not isinstance(entry.get("text"), str) or not entry["text"].strip()):
            yield key


def _check_boundary(snapshot: Any) -> None:
    if not _has_cgroup_snapshot(snapshot) or type(snapshot.get("t_utc_ns")) is not int:
        raise DockerError("Missing cgroup boundary timestamp or CPU counters")
    if missing := list(_missing_counters(snapshot)):
        raise DockerError(f"Missing cgroup boundary counters: {', '.join(missing)}")


def _periodic(path: Path, issues: list[str], end_utc_ns: int) -> tuple[int, int, int | None, int | None]:
    """Check persisted records, excluding teardown samples from measured coverage."""
    count = measured = 0
    last = previous = previous_utc = max_gap = None
    if path.is_file():
        with path.open("rb") as stream:
            for index, line in enumerate(stream, 1):
                try:
                    row = json.loads(line)
                    if not _has_cgroup_snapshot(row):
                        raise ValueError
                    last = index
                    if type(row["t_utc_ns"]) is not int:
                        raise ValueError
                    stamp = row["t_mono_ns"]
                    if previous is not None and (stamp <= previous or row["t_utc_ns"] < previous_utc):
                        issues.append("container_clock_regression")
                    if row["t_utc_ns"] <= end_utc_ns:
                        if previous is not None:
                            max_gap = max(max_gap or 0, stamp - previous)
                        measured += 1
                    previous, previous_utc = stamp, row["t_utc_ns"]
                    count += 1
                    issues.extend("unavailable:" + key for key in _missing_counters(row))
                except (ValueError, KeyError, TypeError, AttributeError):
                    issues.append("invalid_periodic_record")
    return count, measured, last, max_gap


def _last_periodic_line(path: Path) -> int | None:
    return _periodic(path, [], 0)[2]


class HarnessSession:
    def __init__(self, archive: RunArchive, instance: str, runtime: Path, recorder: Recorder,
                 interval_ms: int, errors: list[str], profile="standard", plugin=True):
        self.archive = archive
        self.instance = instance
        self.runtime = runtime
        self.recorder = recorder
        self.interval_ms = interval_ms
        self.errors = errors
        self.folder = archive.path / "instances" / instance
        self.control = self.folder / "control"
        self.snapshots = self.control / "tool-snapshots"
        self.samples = self.control / "samples.raw.jsonl"
        self.monitor = self.sampler = None
        self.container = self.pid = self.reader = None
        self.receipt = {}
        self.executions = []
        self.issues = []
        self.sources = CollectionSession(archive, interval_ms, profile, self.issues, plugin)
        self.kernel = KernelMonitor(self.sources.detailed)
        self.host_pid = None
        self.start_utc = None
        self.kernel_relation = "unknown"
        self.baseline_ns = self.start_source = None
        self.limits_verified = self.terminal = False
        self.oom_killed = False

    def start_host(self, pid: int, group=None):
        self.host_pid = pid
        if self.sources.light:
            path = self.folder / "resources/light.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            self.sources.register("light", path, sample_light, pid, path, self.sources.stop, self.interval_ms, group)
        if self.sources.detailed:
            path = self.control / "host-samples.jsonl"
            self.sources.register("host", path, sample_process_tree, pid, path, self.sources.stop,
                                  self.sources.interval_for("host"), instance_id=self.instance,
                                  group=group if self.sources.profile == "standard" else None,
                                  diagnostic=self.sources.profile == "diagnostic", audit_stats=self.sources.audit_stats)
        self.sources.start()

    def attach(self, reader: Image, container: str, pid: int, since: int, timeout: int, resources):
        self.reader, self.container, self.pid = reader, container, pid
        try:
            if self.sources.detailed:
                self.monitor = DockerExecMonitor(container, since)
                if type(self.monitor.process.pid) is int:
                    try:
                        self.sources.observers["docker_events_process"] = psutil.Process(self.monitor.process.pid)
                    except psutil.Error:
                        pass
        except OSError:
            self.issues.append("docker_events_unavailable")
        self.start_source = None
        if self.sources.periodic:
            try:
                with self.recorder.span("sampler_start"):
                    self.sampler = start_sampler(reader, container, pid, str(self.control), self.interval_ms,
                                                 timeout + 20, self.archive.run_id, fixed_limits=True, profile=self.sources.profile)
                    _wait_for_sampler(self.sampler, self.control / "sampler-ready")
                with self.samples.open("rb") as stream:
                    initial = json.loads(stream.readline())
                _check_boundary(initial)
                metadata = json.loads((self.control / "container.json").read_bytes())
                self.start_source = "first_periodic_sample"
            except (DockerError, OSError, ValueError) as exc:
                self.errors.append(f"Periodic sampler failed to start: {exc}")
        if not self.start_source:
            initial = read_namespace(reader, container, pid, harness_boundary="start")
            _check_boundary(initial)
            metadata = initial.pop("container")
            self.archive.write_json(f"instances/{self.instance}/control/container.json", metadata)
            self.archive.write_json(f"instances/{self.instance}/resources/cgroup-start.json", initial)
            self.start_source = "on_demand"
        self.baseline_ns = time.monotonic_ns()
        self.kernel_relation = metadata.get("runner_daemon_kernel", "unknown")
        self.start_utc = initial["t_utc_ns"]
        if metadata["container_id"] != container or metadata["pid"] != pid:
            raise DockerError("Cgroup reader observed a different task container")
        expected = {"cpu.max": f"{resources.cpu_millis * 100} 100000",
                    "memory.max": str(resources.memory_mib * 1024 * 1024),
                    "memory.swap.max": str(resources.swap_mib * 1024 * 1024),
                    "pids.max": str(resources.pids_max)}
        for key, value in expected.items():
            entry = metadata["limits"].get(key)
            if not isinstance(entry, dict) or entry.get("availability") != "ok" or entry.get("text") != value:
                raise DockerError(f"Effective cgroup limit differs for {key}")
        self.limits_verified = True
        if self.sources.detailed and self.host_pid:
            self.kernel.start(self.host_pid, metadata)

    def _terminal(self, final):
        state = container_state(self.container)
        self.oom_killed = state.get("OOMKilled") is True and state.get("Running") is False
        if state.get("Pid") != self.pid:
            raise DockerError("Task container no longer has its initial daemon PID")
        if final is None:
            final = read_namespace(self.reader, self.container, self.pid, harness_boundary="end")
        _check_boundary(final)
        self.archive.write_json(f"instances/{self.instance}/resources/cgroup-end.json", final)
        self.terminal = True

    def _stop_sampler(self):
        (self.control / "stop-sampling").touch()
        receipt = self.control / "sampler-receipt.json"
        _wait_for_sampler(self.sampler, receipt)
        value = json.loads(receipt.read_bytes())
        if not isinstance(value, dict):
            raise ValueError("Invalid sampler receipt")
        self.receipt = value
        if value.get("stop_reason") != "stop_requested":
            self.errors.append(f"Periodic sampler ended early: {value.get('stop_reason')}")
            return
        # The receipt is published after the fresh boundary. Missing or invalid
        # data falls back to the independent reader, including older samplers.
        path = self.control / "terminal.json"
        if path.is_file():
            try:
                data = json.loads(path.read_bytes())
                _check_boundary(data)
                return data
            except (DockerError, OSError, ValueError):
                pass
            finally:
                path.unlink(missing_ok=True)

    def finish(self):
        self.sources.stop.set()
        self.kernel.request_stop()
        if self.pid:
            try:
                with self.recorder.span("terminal_snapshot"):
                    final = None
                    if self.sampler:
                        try:
                            final = self._stop_sampler()
                        except (DockerError, OSError, ValueError) as exc:
                            self.errors.append(f"Periodic sampler did not finish cleanly: {exc}")
                    self._terminal(final)
            except (DockerError, OSError, ValueError) as exc:
                self.errors.append(f"Final cgroup snapshot unavailable: {exc}")
        self.kernel.finish(self.folder)
        if self.sampler:
            try:
                docker("container", "rm", "-f", self.sampler)
            except DockerError as exc:
                self.errors.append(str(exc))
                if not self.receipt:
                    raise ArchiveError("Cannot seal while sampler may still be writing") from exc
        if self.monitor:
            try:
                self.executions = self.monitor.stop()
                self.issues.extend(self.monitor.issues)
            except OSError:
                self.issues.append("docker_events_incomplete")
        self.sources.finish()

    def finalize(self, secret: str | tuple, *, finished_ns: int, end_utc_ns: int, expect_model: bool, execution: str | None = None):
        count, measured, last, gap = _periodic(self.samples, self.issues, end_utc_ns)
        if self.sampler and (type(self.receipt.get("samples")) is not int or count != self.receipt["samples"]):
            self.issues.append("sampler_record_count_mismatch")
        report = self.sources.report(self.samples, self.receipt, self.start_utc, finished_ns, end_utc_ns, self.monitor)
        coverage = {
            "ebpf": self.kernel.report,
            "collection": report, "runner_daemon_kernel": self.kernel_relation,
            "container_observed": self.container is not None, "limits_verified": self.limits_verified,
            "cgroup_start_source": self.start_source,
            "cgroup_start_line": 1 if self.start_source == "first_periodic_sample" else None,
            "cgroup_end_source": "on_demand" if self.terminal else "last_periodic_sample" if last else None,
            "cgroup_end_line": None if self.terminal else last,
            "periodic_sampling": measured > 0, "host_process_sampling": False,
            "max_periodic_gap_ns": gap, "measurement_sample_count": measured,
        }
        if self.baseline_ns is not None and self.sources.periodic:
            interval = self.interval_ms * 1_000_000
            expected = max(1, (finished_ns - self.baseline_ns) // interval)
            coverage.update(expected_sample_count=expected, sample_coverage=min(1.0, measured / expected))
            if gap and gap > 3 * interval:
                self.issues.append("periodic_sampling_gap")
        try:
            trace = collect_trace(self.archive, self.instance, self.runtime, secret, self.executions,
                                  self.issues, self.pid, finished_ns=finished_ns, execution=execution)
            coverage["trace"] = trace
            coverage["host_process_sampling"] = trace["host_process_observations"] > 0
            if expect_model and (not trace["model_turn_count"] or not trace["model_request_count"]):
                trace["issues"].append("no_model_events")
            if expect_model and "release" not in trace["runner_phases"]:
                trace["issues"].append("missing_release_event")
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            coverage["trace"] = {"issues": sorted(set(self.issues + ["trace_unavailable"]))}
            self.errors.append(f"Trace collection failed: {type(exc).__name__}")
        if (self.sampler and not self.receipt) or "trace_unavailable" in coverage["trace"]["issues"]:
            coverage["trace"]["issues"].append("layout_retained_live_files")
        else:
            try:
                finalize_resources(self.archive, self.instance)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                coverage["trace"]["issues"].append("layout_organization_failed")
                self.errors.append(f"Harness archive layout failed: {type(exc).__name__}")
        actual = {"light": report["observed"].get("light", False), "system": report["observed"].get("system", False),
                  "container": measured > 0, "host": coverage["host_process_sampling"],
                  "docker_events": self.monitor is not None and not self.monitor.issues,
                  "plugin": bool(coverage["trace"].get("model_request_count") if expect_model else
                                 coverage["trace"].get("tool_execution_count"))}
        report.pop("observed")
        report["available"] = [key for key, value in actual.items() if value]
        report["missing"] = sorted(set(report["required"]) - set(report["available"]))
        complete = (self.limits_verified and self.terminal and not report["missing"]
                    and not coverage["trace"]["issues"] and (not self.sources.periodic or (
                        self.start_source == "first_periodic_sample" and self.receipt.get("stop_reason") == "stop_requested"
                        and coverage.get("sample_coverage", 0) >= 0.95)))
        return coverage, complete
