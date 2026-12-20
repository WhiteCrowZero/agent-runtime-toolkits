"""Source lifecycle and persisted quality evidence for a serial Harness run."""

import json
import os
import time
from threading import Event, Thread

import psutil

from agent_runtime_toolkits.archive.store import ArchiveError
from agent_runtime_toolkits.collectors.light import sample_light, summarize_light
from agent_runtime_toolkits.collectors.process_tree import sample_process_tree
from agent_runtime_toolkits.collectors.quality import SampleQuality
from agent_runtime_toolkits.collectors.system import sample_system

PROFILES = ("off", "light", "basic", "standard", "diagnostic")


def summarize(path, issues, source, interval_ms, start, end, *, utc=False, diagnostic=False):
    """Read every row, keeping memory bounded even for long runs."""
    count = measured = duration = 0
    first = previous = gap = peak = kernel = None
    quality = SampleQuality(source, diagnostic)
    if path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    stamp = row["t_utc_ns" if utc else "t_mono_ns"]
                    elapsed = row["read_duration_ns"]
                    if not (type(stamp) is int and type(elapsed) is int and elapsed >= 0):
                        raise ValueError
                    if source == "system":
                        if row["seq"] != count + 1 or not row["cpu"] or not row["memory_bytes"]:
                            issues.append("system_incomplete")

                    count += 1
                    if start is None or not start <= stamp <= end:
                        continue
                    if source == "container":
                        files = row["files"]
                        peak = max(peak or 0, int(files["memory.current"]["text"]))
                        if files.get("memory.peak", {}).get("availability") == "ok":
                            kernel = max(kernel or 0, int(files["memory.peak"]["text"]))
                    quality.observe(row)
                    if previous is not None:
                        if stamp <= previous:
                            issues.append(source + "_clock_regression")
                        gap = max(gap or 0, stamp - previous)
                    first = first if first is not None else stamp
                    previous = stamp
                    measured += 1
                    duration += elapsed
                except (TypeError, KeyError, ValueError, AttributeError):
                    issues.append("invalid_" + source + "_record")
    period = interval_ms * 1_000_000
    expected = max(1, (end - start) // period) if start is not None else None
    head = first - start if first is not None else None
    tail = end - previous if previous is not None else None
    coverage = min(1.0, measured / expected) if expected else None
    if not measured or coverage < 0.95 or max(gap or 0, head or 0, tail or 0) > 3 * period:
        issues.append(source + "_sampling_gap")
    result = dict(
        samples=count,
        measured=measured,
        window_start_ns=start, window_end_ns=end,
        expected=expected,
        coverage=coverage,
        requested_interval_ms=interval_ms,
        max_gap_ns=gap,
        head_gap_ns=head,
        tail_gap_ns=tail,
        mean_interval_ns=(previous - first) // (measured - 1) if measured > 1 else None,
        read_duration_ns=duration if measured else None,
        **quality.report(),
    )
    if source == "container":
        result.update(sampled_memory_max_bytes=peak, kernel_memory_peak_bytes=kernel)
    return result


class CollectionSession:
    def __init__(self, archive, interval_ms, profile, issues, plugin):
        self.archive, self.interval_ms, self.profile = archive, interval_ms, profile
        if profile not in PROFILES or type(interval_ms) is not int or interval_ms < 1:
            raise ValueError("Invalid collection settings")
        self.issues = issues
        self.stop = Event()
        self.workers = {}
        self.observers = {}
        self.cpu_ns = {}
        self.audit_stats = {}
        self.start_ns = None
        self.detailed = profile in ("standard", "diagnostic")
        self.plugin = self.detailed and plugin
        self.light = profile in ("light", "standard")
        self.periodic = profile not in ("off", "light")

    def interval_for(self, source):
        # Keep fast accounting independent of smaps walks and machine-wide sensors.
        if self.profile == "standard" and source in ("host", "system"):
            return max(2000, self.interval_ms)
        return self.interval_ms

    def register(self, name, path, target, *args, **kwargs):
        def run():
            start = time.thread_time_ns()
            try:
                target(*args, **kwargs)
            except Exception as exc:
                self.issues.append(name + "_sampler_failed:" + type(exc).__name__)
            finally:
                self.cpu_ns[name] = time.thread_time_ns() - start

        if self.start_ns is not None:
            raise ValueError("Registration is closed")
        if name in self.workers:
            raise ValueError("Duplicate collector")
        self.workers[name] = (path, Thread(target=run, name="art-" + name, daemon=True))

    def start_processes(self, pid, group, instance, fast_path, detail_path, *, workload=False):
        """Each component owns its threads, audit statistics and observation window."""
        if self.light:
            fast_path.parent.mkdir(parents=True, exist_ok=True)
            self.register("light", fast_path, sample_light, pid, fast_path, self.stop, self.interval_ms, group)
        if self.detailed:
            self.register("host", detail_path, sample_process_tree, pid, detail_path, self.stop,
                          self.interval_for("host"), instance_id=instance, workload=workload,
                          group=group if self.profile == "standard" else None,
                          diagnostic=self.profile == "diagnostic", audit_stats=self.audit_stats)
        self.start(include_system=not workload)

    def start(self, *, include_system=True):
        if self.periodic and include_system:
            self.observers["runner_process"] = psutil.Process()
            if self.detailed:
                self.observers["docker_events_process"] = None
            path = self.archive.path / "system.jsonl"
            self.register(
                "system",
                path,
                sample_system,
                path,
                self.stop,
                self.interval_for("system"),
                self.archive.run_id,
                self.profile == "diagnostic",
                self.observers,
            )
        self.start_ns = time.monotonic_ns()
        for _, thread in self.workers.values():
            thread.start()

    def finish(self):
        self.stop.set()
        for _, thread in self.workers.values():
            if thread.ident is not None:
                thread.join(timeout=3)
        if any(t.is_alive() for _, t in self.workers.values()):
            raise ArchiveError("Cannot seal while collector is writing")
        self.end_ns = time.monotonic_ns()

    def report(self, samples, receipt, start_utc, end_ns, end_utc, monitor, *, workload=None):
        sources = {}
        receipts = {}
        required = (["system", "container"] if self.periodic else []) + (
            ["host", "docker_events"] if self.detailed else []
        )
        if workload is not None:
            required = [key for key in required if key not in ("container", "docker_events")]
            required.append("workload")
            if self.detailed:
                required.append("workload_host")
        if self.light:
            required.append("light")
        # Edge always records semantic events in the gateway, including light runs.
        if self.plugin or workload is not None:
            required.append("plugin")
        with self.archive.jsonl("collector.jsonl") as append:

            def emit(name, scope, clock, cpu, rss, written, quality):
                receipts[name] = append(
                    dict(
                        schema_version=1,
                        run_id=self.archive.run_id,
                        source=name,
                        scope=scope,
                        clock=clock,
                        collector_cpu_ns=cpu,
                        collector_peak_rss_bytes=rss,
                        written_bytes=written,
                        **quality,
                    )
                )

            def component(session, end, role):
                for source, (path, _) in session.workers.items():
                    name = source if role == "harness" else {"light": "workload", "host": "workload_host"}[source]
                    if not path.is_file():
                        self.issues.append(name + "_missing")
                        continue
                    cpu = session.cpu_ns.get(source)
                    if source == "light":
                        q = summarize_light(path, session.start_ns, end, session.interval_ms)
                        if q["coverage"] < .95 or q["max_gap_ns"] > session.interval_ms * 3_000_000:
                            self.issues.append(name + "_sampling_gap")
                        scope = q["scope_identity"][0] if q["scope_identity"] else "unknown"
                    else:
                        issues = []
                        q = summarize(path, issues, source, session.interval_for(source), session.start_ns, end,
                                      diagnostic=session.profile == "diagnostic")
                        self.issues.extend(("workload_" if role == "workload" else "") + i for i in issues)
                        scope = "runner_host" if source == "system" else role + "_host_process_tree"
                        if source == "host" and session.audit_stats:
                            q["global_audit"] = dict(session.audit_stats)
                            if cpu is not None:
                                cpu += session.audit_stats["cpu_ns"]
                    sources[name] = q
                    emit(name, scope, "host_monotonic", cpu, None, path.stat().st_size, q)

            component(self, end_ns, "harness")
            if workload is not None:
                component(workload, workload.end_ns, "workload")
            elif self.periodic:
                q = summarize(samples, self.issues, "container", self.interval_ms, start_utc, end_utc, utc=True, diagnostic=self.profile == "diagnostic")
                if self.profile == "standard" and start_utc is not None:
                    detail_ms = self.interval_for("host")
                    expected = max(1, (end_utc - start_utc) // (detail_ms * 1_000_000))
                    full = q.get("sample_kinds", {}).get("full", 0)
                    q.update(detail_interval_ms=detail_ms, detail_expected=expected,
                             detail_coverage=min(1.0, full / expected))
                    if receipt.get("detail_interval_ms") != detail_ms or q["detail_coverage"] < .95:
                        self.issues.append("container_detail_sampling_gap")
                sources["container"] = q
                written = sum(
                    f.stat().st_size
                    for f in samples.parent.rglob("*")
                    if f.is_file() and f.name != "host-samples.jsonl"
                )
                emit(
                    "container",
                    "task_container",
                    "daemon_utc",
                    receipt.get("collector_cpu_ns"),
                    receipt.get("collector_peak_rss_bytes"),
                    written,
                    q,
                )
            if monitor is not None:
                cpu = getattr(monitor, "cpu_ns", None)
                emit(
                    "docker_events",
                    "task_container",
                    "daemon_utc",
                    cpu if type(cpu) is int else None,
                    None,
                    None,
                    {},
                )
        return dict(
            profile=self.profile,
            required=required,
            receipts=receipts,
            observed={k: bool(v["measured"]) for k, v in sources.items()},
            units={
                "clock": "ns",
                "cpu_ticks_per_s": os.sysconf("SC_CLK_TCK"),
                "page_bytes": os.sysconf("SC_PAGE_SIZE"),
                "pressure_total": "us",
            },
        )
