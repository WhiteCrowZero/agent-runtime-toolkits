"""Coverage denominators are observations, not timer ticks. Zero is a valid observation."""

from collections import Counter


def complete_memory(process):
    return all(type(process.get(name)) is int and process[name] >= 0 for name in (
        "rss_bytes", "pss_bytes", "uss_bytes", "rss_anon_bytes", "rss_file_bytes", "swap_bytes",
    ))


class Fields:
    def __init__(self, unit):
        self.unit = unit
        self.expected = 0
        self.valid = Counter()
        self.missing = {}

    def add(self, key, value, reason=None):
        if value is not None:
            self.valid[key] += 1
        else:
            self.missing.setdefault(key, Counter())[reason or "not_reported"] += 1

    def report(self):
        result = {}
        for name in sorted(self.valid.keys() | self.missing.keys()):
            reasons = self.missing.get(name, Counter()).copy()
            gap = self.expected - self.valid[name] - sum(reasons.values())
            if gap > 0:
                reasons["not_reported"] += gap
            result[name] = dict(valid=self.valid[name], missing=dict(reasons))
        return dict(unit=self.unit, expected=self.expected, fields=result)


class SampleQuality:
    def __init__(self, source, diagnostic):
        self.source = source
        self.diagnostic = diagnostic
        self.samples = Fields("sample")
        self.processes = Fields("visible_process")
        self.skipped = Counter()
        self.kinds = Counter()
        self.discovery = Counter()
        self.fallbacks = Counter()

    def observe(self, row):
        stats = self.samples
        stats.expected += 1
        if self.source == "system":
            for key in (
                "cpu",
                "memory_bytes",
                "swap_pages",
                "reclaim",
                "zram",
                "disk",
                "network",
                "cpu_pressure",
                "memory_pressure",
                "io_pressure",
                "frequency_khz",
                "temperature_millidegrees_c",
                "per_cpu_ticks",
            ):
                reason = row["unavailable"].get(key)
                stats.add(
                    key, row.get(key), "disabled" if key == "per_cpu_ticks" and not self.diagnostic else reason
                )
            for key in ("runner_process", "docker_events_process"):
                record = row.get(key)
                why = row["unavailable"].get(key, "disabled")
                stats.add(key, record, why)
                stats.add(
                    key + ".io", (record or {}).get("write_bytes"), record.get("io_reason") if record else why
                )
            for name in (
                "pgfault",
                "pgmajfault",
                "oom_kill",
                "pgscan_direct",
                "pgscan_kswapd",
                "pgsteal_direct",
                "pgsteal_kswapd",
                "workingset_refault_anon",
                "workingset_refault_file",
            ):
                stats.add(
                    "reclaim." + name,
                    (row.get("reclaim") or {}).get(name),
                    row["unavailable"].get("reclaim", "field_missing"),
                )
            return
        host = self.source == "host"
        if host and "discovery" in row:
            info = row["discovery"]
            self.discovery[info["method"]] += 1
            if "fallback" in info:
                self.fallbacks[info["fallback"]] += 1
        if not host:
            kind = row.get("sample_kind")
            if kind is not None:
                if kind not in ("full", "core"):
                    raise ValueError("Invalid container sample kind")
                self.kinds[kind] += 1
            if kind == "core":
                for key in ("memory.swap.current", "memory.stat", "pids.peak", "io.stat", "cpu.pressure",
                            "memory.pressure", "io.pressure", "cgroup.threads", "proc_net_dev", "thread_count"):
                    stats.add(key, None, "not_scheduled")
            for name, item in row["files"].items():
                ok = item.get("availability") == "ok"
                stats.add(name, item.get("text") if ok else None, item.get("reason") or item.get("availability"))
            for key in (("process_count",) if kind == "core" else ("process_count", "thread_count")):
                stats.add(key, row.get(key))
            if not row.get("process_detail", True):
                return
        skipped = row.get("skipped_processes", [])
        if isinstance(skipped, int):
            self.skipped.update(row.get("skipped_reasons", {"unavailable": skipped}))
        else:
            self.skipped.update(p["reason"] for p in skipped)
        for proc in row.get("processes", []):
            fields = self.processes
            fields.expected += 1
            for name in (
                "cpu_usec",
                "rss_bytes",
                "thread_count",
                "pid_namespace",
                *(
                    (
                        "create_time_s",
                        "cgroup",
                        "user_cpu_us",
                        "system_cpu_us",
                        "voluntary_switches",
                        "involuntary_switches",
                        "minor_faults",
                        "major_faults",
                    )
                    if host
                    else ("start_ticks",)
                ),
            ):
                fields.add(name, proc.get(name), proc.get(name + "_reason"))
            if host:
                for name in (
                    "pss_bytes",
                    "uss_bytes",
                    "rss_anon_bytes",
                    "rss_file_bytes",
                    "rss_shmem_bytes",
                    "swap_bytes",
                ):
                    filename = "smaps_rollup" if name in ("pss_bytes", "uss_bytes") else "status"
                    why = proc.get("memory_availability", {}).get(filename)
                    fields.add(name, proc.get(name), "field_missing" if why == "ok" else why)
            io = proc.get("io") or {}
            fields.add(
                "io",
                io if io and io.get("availability", "ok") == "ok" else None,
                "disabled" if not self.diagnostic else proc.get("io_reason") or io.get("reason"),
            )

    def report(self):
        report = {"sample_fields": self.samples.report()}
        if self.source != "system":
            report.update(process_fields=self.processes.report(), skipped_processes=dict(self.skipped))
        if self.kinds:
            report["sample_kinds"] = dict(self.kinds)
        if self.discovery:
            report.update(discovery_methods=dict(self.discovery), discovery_fallbacks=dict(self.fallbacks))
        return report


def trace_quality(requests, contexts, calls):
    groups = {}
    for name, rows, keys in (
        (
            "request",
            requests,
            (
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "cached_tokens",
                "cache_write_tokens",
                "reasoning_tokens",
                "first_content_ns",
                "last_content_ns",
                "response_id",
            ),
        ),
        (
            "context",
            contexts,
            ("message_count", "context_bytes", "tool_definition_bytes", "trajectory_bytes_at_request"),
        ),
        (
            "tool",
            calls,
            (
                "returncode",
                "combined_output_bytes",
                "observation_bytes",
                "elided_bytes",
                "next_context_bytes",
                "before_snapshot_id",
                "after_snapshot_id",
            ),
        ),
    ):
        group = Fields(name)
        for row in rows:
            group.expected += 1
            for key in keys:
                group.add(key, row.get(key), row.get(key + "_reason"))
        groups[name] = group.report()
    return groups
