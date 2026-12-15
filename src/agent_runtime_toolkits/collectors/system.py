"""Linux runner-side observations. Counters retain their scope and native units."""

import json
import time
from functools import partial
from pathlib import Path


def _memory(text):
    fields = {row.split(":")[0]: int(row.split()[1]) * 1024 for row in text.splitlines() if row.endswith(" kB")}
    return {key: fields[key] for key in ("MemTotal", "MemAvailable", "MemFree", "Cached", "SwapTotal", "SwapFree")}


def _cpu(text):
    rows = {line.split()[0]: line.split()[1:] for line in text.splitlines() if line}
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


def _sensors(root, pattern):
    paths = sorted(root.glob(pattern))
    if not paths:
        raise FileNotFoundError
    return {str(p.relative_to(root)): int(p.read_text()) for p in paths}


def system_sample(proc=Path("/proc"), sys=Path("/sys"), *, diagnostic=False):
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
            for f in map(str.split, (proc / "diskstats").read_text().splitlines())
            if not f[2].startswith(("loop", "ram"))
        }

    def net():
        return {
            name.strip(): {"rx_bytes": int(row.split()[0]), "tx_bytes": int(row.split()[8])}
            for name, row in (s.rsplit(":", 1) for s in (proc / "net/dev").read_text().splitlines()[2:])
        }

    collect("cpu", lambda: _cpu((proc / "stat").read_text()))
    collect("memory_bytes", lambda: _memory((proc / "meminfo").read_text()))
    collect(
        "swap_pages",
        lambda: {
            k: int(v)
            for k, v in map(str.split, (proc / "vmstat").read_text().splitlines())
            if k in ("pswpin", "pswpout")
        },
    )
    for kind in ("cpu", "memory", "io"):
        collect(kind + "_pressure", lambda: _psi((proc / "pressure" / kind).read_text()))
    collect("disk", disk)
    collect("network", net)
    collect("frequency_khz", partial(_sensors, sys, "devices/system/cpu/cpufreq/policy*/scaling_cur_freq"))
    collect("temperature_millidegrees_c", partial(_sensors, sys, "class/thermal/thermal_zone*/temp"))
    if diagnostic:
        collect(
            "per_cpu_ticks",
            lambda: {
                f[0]: list(map(int, f[1:9]))
                for f in map(str.split, (proc / "stat").read_text().splitlines())
                if f[0].startswith("cpu") and f[0][3:]
            },
        )
    result["read_duration_ns"] = time.monotonic_ns() - start
    return result


def sample_system(path, stop, interval_ms, run_id, diagnostic):
    with path.open("x", encoding="utf-8") as stream:
        seq = 0
        while not stop.is_set():
            row = system_sample(diagnostic=diagnostic)
            seq += 1
            stream.write(json.dumps(dict(row, schema_version=1, run_id=run_id, seq=seq)) + "\n")
            stream.flush()
            stop.wait(max(0, interval_ms / 1000 - (time.monotonic_ns() - row["t_mono_ns"]) / 1e9))
