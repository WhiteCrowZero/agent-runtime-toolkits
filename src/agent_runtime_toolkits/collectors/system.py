"""Linux runner-side observations. Counters retain their scope and native units."""

import json
import time
from functools import cache
from pathlib import Path

import psutil


def _memory(text):
    keys = ("MemTotal", "MemAvailable", "MemFree", "Cached", "SwapTotal", "SwapFree")
    fields = {}
    for row in text.splitlines():
        key, _, value = row.partition(":")
        if key in keys and value.endswith(" kB"):
            fields[key] = int(value[:-3]) * 1024
            if len(fields) == len(keys):
                return fields
    raise KeyError("incomplete meminfo")


def _cpu(text):
    # Avoid tokenizing per-core and interrupt counters on the standard path.
    rows = {}
    for line in text.splitlines():
        if line.startswith(("cpu ", "ctxt ", "procs_running ", "procs_blocked ")):
            key, *fields = line.split()
            rows[key] = fields
    return {
        "ticks": dict(
            zip(("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"), map(int, rows["cpu"]))
        ),
        **{name: int(rows[name][0]) for name in ("ctxt", "procs_running", "procs_blocked")},
    }


def _psi(text):
    return {
        line.split()[0]: {
            k: int(v) if k == "total" else float(v) for k, v in (x.split("=") for x in line.split()[1:])
        }
        for line in text.splitlines()
    }


class SensorPaths:
    """Cache sysfs discovery per run, never the values read from sensors."""

    def __init__(self):
        self.paths = {}
        self.refresh_at = 0

    def find(self, root, pattern, now):
        if now >= self.refresh_at:
            self.paths.clear()
            self.refresh_at = now + 5_000_000_000
        key = (root, pattern)
        if key not in self.paths:
            self.paths[key] = sorted(root.glob(pattern))
        if not self.paths[key]:
            raise FileNotFoundError
        return self.paths[key]


def system_sample(proc=Path("/proc"), sys=Path("/sys"), *, diagnostic=False, sensors=None):
    sensors = sensors or SensorPaths()
    start = time.monotonic_ns()
    result = {"scope": "runner_host", "t_mono_ns": start, "t_utc_ns": time.time_ns(), "unavailable": {}}

    def collect(name, read):
        try:
            value = read()
            if not value:
                raise ValueError
            result[name] = value
        except (OSError, ValueError, IndexError, KeyError) as exc:
            result[name] = None
            result["unavailable"][name] = type(exc).__name__

    def disk():
        return {
            f[2]: {"read_bytes": int(f[5]) * 512, "write_bytes": int(f[9]) * 512}
            for f in map(str.split, (proc / "diskstats").read_text(encoding="utf-8").splitlines())
            if not f[2].startswith(("loop", "ram"))
        }

    def net():
        return {
            name.strip(): {"rx_bytes": int(fields[0]), "tx_bytes": int(fields[8])}
            for name, row in (s.rsplit(":", 1) for s in (proc / "net/dev").read_text(encoding="utf-8").splitlines()[2:])
            for fields in (row.split(),)
        }

    @cache
    def stat():
        return (proc / "stat").read_text(encoding="ascii")

    collect("cpu", lambda: _cpu(stat()))
    collect("memory_bytes", lambda: _memory((proc / "meminfo").read_text(encoding="ascii")))

    @cache
    def vmstat():
        prefixes = ("pswpin ", "pswpout ", "pgfault ", "pgmajfault ", "oom_kill ", "pgscan_direct ",
                    "pgscan_kswapd ", "pgsteal_direct ", "pgsteal_kswapd ", "workingset_refault_")
        return dict(line.split() for line in (proc / "vmstat").read_text(encoding="ascii").splitlines()
                    if line.startswith(prefixes))

    collect(
        "swap_pages",
        lambda: {
            k: int(v)
            for k, v in vmstat().items()
            if k in ("pswpin", "pswpout")
        },
    )
    collect("reclaim", lambda: {
        k: int(v) for k, v in vmstat().items()
        if k in ("pgfault", "pgmajfault", "oom_kill", "pgscan_direct", "pgscan_kswapd",
                 "pgsteal_direct", "pgsteal_kswapd", "workingset_refault_anon", "workingset_refault_file")})

    def zram():
        paths = sensors.find(sys, "block/zram*/mm_stat", start)
        return {p.parent.name: dict(zip(("original_bytes", "compressed_bytes", "memory_used_bytes"),
                                        map(int, p.read_text(encoding="ascii").split()[:3]), strict=True)) for p in paths}

    collect("zram", zram)
    for kind in ("cpu", "memory", "io"):
        collect(kind + "_pressure", lambda: _psi((proc / "pressure" / kind).read_text(encoding="ascii")))
    collect("disk", disk)
    collect("network", net)

    def readings(pattern):
        return {str(p.relative_to(sys)): int(p.read_text(encoding="ascii")) for p in sensors.find(sys, pattern, start)}

    collect("frequency_khz", lambda: readings("devices/system/cpu/cpufreq/policy*/scaling_cur_freq"))
    collect("temperature_millidegrees_c", lambda: readings("class/thermal/thermal_zone*/temp"))
    if diagnostic:
        collect(
            "per_cpu_ticks",
            lambda: {
                f[0]: list(map(int, f[1:9]))
                for f in map(str.split, stat().splitlines())
                if f[0].startswith("cpu") and f[0][3:]
            },
        )
    result["read_duration_ns"] = time.monotonic_ns() - start
    return result


def _observer(process):
    """Process totals include all threads. Never add thread CPU to these totals."""
    try:
        with process.oneshot():
            cpu = process.cpu_times()
            record = dict(pid=process.pid, create_time_s=process.create_time(),
                          rss_bytes=process.memory_info().rss,
                          user_cpu_us=round(cpu.user*1e6), system_cpu_us=round(cpu.system*1e6))
            try:
                io = process.io_counters()
                record.update(read_bytes=io.read_bytes, write_bytes=io.write_bytes)
            except (psutil.Error, OSError, AttributeError) as exc:
                record["io_reason"] = type(exc).__name__
        if process.is_running():
            return record, None
        return None, "exited_or_reused"
    except (psutil.Error, OSError) as exc:
        return None, type(exc).__name__


def sample_system(path, stop, interval_ms, run_id, diagnostic, observers):
    with path.open("x", encoding="utf-8") as stream:
        sensors = SensorPaths()
        seq = 0
        deadline = time.monotonic_ns()
        while not stop.is_set():
            row = system_sample(diagnostic=diagnostic, sensors=sensors)
            for name, process in observers.copy().items():
                row[name], reason = _observer(process) if process else (None, "not_active")
                if reason:
                    row["unavailable"][name] = reason
            row["read_duration_ns"] = time.monotonic_ns() - row["t_mono_ns"]
            seq += 1
            stream.write(json.dumps(dict(row, schema_version=1, run_id=run_id, seq=seq)) + "\n")
            stream.flush()
            deadline = max(deadline + interval_ms * 1_000_000, time.monotonic_ns())
            stop.wait(max(0, deadline - time.monotonic_ns()) / 1e9)
