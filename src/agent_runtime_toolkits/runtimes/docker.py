"""Docker CLI primitives and daemon-side resource-group discovery."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Literal


class DockerError(RuntimeError):
    """Docker could not complete the requested operation."""


def docker(*args: str, timeout: int = 20, include_stderr: bool = False) -> str:
    try:
        process = subprocess.run(
            ("docker", *args), capture_output=True, timeout=timeout,
            encoding="utf-8", errors="replace", check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DockerError(f"Docker {args[0]}: {exc}") from exc
    if process.returncode:
        raise DockerError(f"Docker {args[0]}: {process.stderr.strip()}")
    if include_stderr:
        return (process.stdout + process.stderr).strip()
    return process.stdout.strip()


def docker_info() -> dict[str, str]:
    template = '{{json .ServerVersion}} {{json .CgroupVersion}} {{json .CgroupDriver}} {{json .OperatingSystem}} {{json .ID}}'
    raw = docker("info", "--format", template)
    decoder = json.JSONDecoder()
    values = {}
    for name in ("server_version", "cgroup_version", "cgroup_driver", "operating_system", "daemon_id"):
        try:
            value, end = decoder.raw_decode(raw)
        except ValueError as exc:
            raise DockerError("Docker returned an invalid environment report") from exc
        values[name] = str(value)
        raw = raw[end:].lstrip()
    return values


@dataclass(frozen=True, slots=True)
class Image:
    id: str
    os: str
    architecture: str
    digests: tuple[str, ...]


def local_image(reference: str) -> Image:
    raw = docker("image", "inspect", "--format", "{{json .}}", "--", reference)
    try:
        details = json.loads(raw)
        image = Image(
            details["Id"], details["Os"], details["Architecture"], tuple(details["RepoDigests"] or ()),
        )
    except (TypeError, KeyError, ValueError) as exc:
        raise DockerError("Docker returned invalid image metadata") from exc
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image.id):
        raise DockerError("Docker image ID is not content-addressed")
    return image


def container_id(raw: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", raw):
        raise DockerError(f"Invalid container ID returned by Docker: {raw!r}")
    return raw


def container_state(instance: str) -> dict[str, Any]:
    raw = docker("container", "inspect", "--format", "{{json .State}}", instance)
    try:
        state = json.loads(raw)
    except ValueError as exc:
        raise DockerError("Docker returned invalid container state") from exc
    if not isinstance(state, dict):
        raise DockerError("Docker returned invalid container state")
    return state


# The caller supplies an immutable container ID and daemon-side PID. Probe
# paths are derived inside the daemon's PID and cgroup namespaces.
CGROUP_READER = r"""
import json
import os
from pathlib import Path
import resource
import select
import sys
import time

instance, pid_text, runner_boot, *sampling = sys.argv[1:]
mode = sampling.pop() if sampling and sampling[-1] in ("start", "end", "fixed") else None
detail = sampling.pop() if len(sampling) == 3 else "standard"
pid = int(pid_text)
proc = Path(os.sep) / "proc"
root = Path(os.sep) / "sys" / "fs" / "cgroup"

def group_for(process):
    return next(entry[3:] for entry in (proc / str(process) / "cgroup")
                .read_text(encoding="ascii").splitlines() if entry.startswith("0::"))

group = group_for(pid)
collector_group = group_for("self")
if Path(group).name not in (instance, f"docker-{instance}.scope"):
    raise SystemExit("Docker PID does not resolve to the expected container cgroup")
if group == collector_group or collector_group.startswith(group + "/"):
    raise SystemExit("Reader is inside the measured cgroup")
scope = root.joinpath(*Path(group).parts[1:]).resolve()
if scope == root or not scope.is_relative_to(root):
    raise SystemExit("Invalid container cgroup path")

sources = {
    name: scope / name for name in (
        "cpu.max", "cpu.stat", "memory.max", "memory.current", "memory.swap.max", "memory.swap.current",
        "memory.events", "memory.stat", "memory.peak", "pids.max", "pids.current",
        "pids.peak", "io.stat", "cpu.pressure", "memory.pressure", "io.pressure",
        "cgroup.procs", "cgroup.threads",
    )
}
sources["proc_net_dev"] = proc / str(pid) / "net" / "dev"
identity = {"pid": pid, "group": group, "collector_group": collector_group}
if mode:
    limits = {key: sources.pop(key) for key in ("cpu.max", "memory.max", "memory.swap.max", "pids.max")}
clock_ticks = os.sysconf("SC_CLK_TCK")
page_size = os.sysconf("SC_PAGESIZE")

def processes(files):
    stats, skipped = [], []
    for identifier in files.get("cgroup.procs", {}).get("text", "").split():
        try:
            state = (proc / identifier / "stat").read_text(encoding="utf-8", errors="replace")
            head, _, tail = state.rpartition(") ")
            fields = tail.split()
            extra = {}
            if group_for(identifier) != group:
                raise ValueError("changed group")
            try:
                extra["pid_namespace"] = os.readlink(proc / identifier / "ns/pid")
            except OSError as exc:
                extra.update(pid_namespace=None, pid_namespace_reason=type(exc).__name__)
            if detail == "diagnostic":
                extra["io"] = read_files({"io": proc / identifier / "io"})["io"]
            latest = (proc / identifier / "stat").read_bytes().rpartition(b") ")[2].split(None, 20)
            if int(fields[19]) != int(latest[19]):
                raise ValueError("reused pid")
            stats.append({
                "role": "Environment" if int(identifier) == pid else "Tool",
                "role_basis": "container_init" if int(identifier) == pid else "task_container_cgroup", **extra,
                "pid": int(identifier), "parent_pid": int(fields[1]),
                "name": head.partition(" (")[2],
                "start_ticks": int(fields[19]), "thread_count": int(fields[17]),
                "cpu_usec": (int(fields[11]) + int(fields[12])) * 1_000_000 // clock_ticks,
                "rss_bytes": int(fields[21]) * page_size,
            })
        except (OSError, IndexError, ValueError, StopIteration) as exc:
            skipped.append({"pid": int(identifier), "reason": type(exc).__name__})
    return stats, skipped

def read_files(paths):
    files = {}
    for name, path in paths.items():
        try:
            files[name] = {"availability": "ok", "text": path.read_text(encoding="ascii").strip()}
        except FileNotFoundError:
            files[name] = {"availability": "unsupported", "reason": "file_absent"}
        except PermissionError:
            files[name] = {"availability": "permission_denied", "reason": "permission_denied"}
        except OSError as exc:
            files[name] = {"availability": "read_error", "reason": type(exc).__name__}
    return files

def container_metadata():
    relation = "unknown"
    try:
        boot = (proc / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        if runner_boot and boot:
            relation = "same_boot" if runner_boot == boot else "different_boot"
    except OSError:
        pass
    return {"container_id": instance, **identity, "limits": read_files(limits), "runner_daemon_kernel": relation}

# Keep fast records small. Use a fresh open for variable-length PID lists.
hot = ("cpu.stat", "memory.current", "memory.events", "pids.current", "memory.peak")
fds = {}

def core_files():
    files = read_files({"cgroup.procs": sources["cgroup.procs"]})
    for key in hot:
        try:
            if key not in fds:
                fds[key] = os.open(sources[key], os.O_RDONLY | os.O_CLOEXEC)
            raw = os.pread(fds[key], 4096, 0)
            if not raw or len(raw) == 4096:
                raise OSError("unexpected counter size")
            files[key] = {"availability": "ok", "text": raw.decode("ascii").strip()}
        except OSError:
            files.update(read_files({key: sources[key]}))
    return files

def snapshot(core=False):
    started = time.monotonic_ns()
    files = core_files() if core else read_files(sources)
    include_processes = not core and detail != "basic"
    stats, skipped = processes(files) if include_processes else ([], [])
    def count(name):
        return len(files[name]["text"].split()) if name in files and files[name]["availability"] == "ok" else None
    return {
        "sample_kind": "core" if core else "full",
        "process_count": count("cgroup.procs"), "thread_count": count("cgroup.threads"),
        "process_detail": include_processes, "skipped_processes": skipped,
        "read_duration_ns": time.monotonic_ns()-started,
        **(identity if not mode else {}),
        "read_start_mono_ns": started, "t_mono_ns": time.monotonic_ns(), "t_utc_ns": time.time_ns(),
        "files": files, "processes": stats,
    }

def watch_requests(directory):
    # Linux bind mounts normally deliver file creation events. Retain polling
    # for minimal images and filesystems without notification support.
    fd = -1
    try:
        import ctypes
        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd >= 0:
            for path in (directory, directory / "tool-snapshots/pending"):
                if libc.inotify_add_watch(fd, os.fsencode(path), 0x100 | 0x80) < 0:  # CREATE | MOVED_TO
                    break
            else:
                return fd
    except (ImportError, AttributeError, OSError):
        pass
    if fd >= 0:
        os.close(fd)
    return None

def service_requests(directory):
    # Only the toolkit creates requests. Never derive a resource path from their contents.
    pending = directory / "pending"
    for name in os.listdir(pending):
        if len(name) != 40 or not name.endswith(".request") or any(c not in "0123456789abcdef" for c in name[:32]):
            continue
        request = pending / name
        try:
            if group_for(pid) != group:
                return
            data = snapshot()
            temporary = request.with_suffix(".tmp")
            temporary.write_text(json.dumps(data), encoding="utf-8")
            temporary.replace(directory / request.with_suffix(".json").name)
            request.unlink(missing_ok=True)
        except (OSError, StopIteration):
            return

if not sampling:
    data = snapshot()
    if mode == "start":
        data["container"] = container_metadata()
    elif mode == "end":
        # The independent terminal reader has its own cgroup.
        data["collector_group"] = collector_group
    data["collector_cpu_ns"] = time.process_time_ns()
    data["collector_peak_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    print(json.dumps(data))
else:
    interval_ns = int(sampling[0]) * 1_000_000
    control = Path(os.sep) / "control"
    if mode == "fixed":
        temporary = control / "container.tmp"
        temporary.write_text(json.dumps(container_metadata()), encoding="utf-8")
        temporary.replace(control / "container.json")
    requests = control / "tool-snapshots"
    triggered = (requests / "pending").is_dir()
    watcher = watch_requests(control) if triggered else None
    deadline = time.monotonic_ns()
    end = deadline + int(sampling[1]) * 1_000_000_000
    count = 0
    stop = control / "stop-sampling"
    stop_reason = "duration_elapsed"
    detail_period = max(interval_ns, 2_000_000_000) if mode == "fixed" and detail == "standard" else interval_ns
    next_detail = flush_at = deadline
    with (control / "samples.raw.jsonl").open("x", encoding="utf-8") as stream:
        while time.monotonic_ns() < end:
            if stop.exists():
                stop_reason = "stop_requested"
                break
            try:
                live = group_for(pid) == group
            except (FileNotFoundError, ProcessLookupError, StopIteration):
                live = False
            if not live:
                stop_reason = "target_exited"
                break
            core = deadline < next_detail
            data = snapshot(core)
            if not core:
                next_detail += ((deadline - next_detail) // detail_period + 1) * detail_period
            if data["files"]["cpu.stat"]["availability"] != "ok":
                stop_reason = "cpu_stat_unavailable"
                break
            stream.write(json.dumps(data, separators=(",", ":")) + "\n")
            if deadline >= flush_at:
                stream.flush()
                flush_at = deadline + 5_000_000_000
            count += 1
            if count == 1:
                (control / "sampler-ready").touch()
            deadline += max(1, (time.monotonic_ns() - deadline) // interval_ns + 1) * interval_ns
            while not stop.exists():
                if triggered:
                    service_requests(requests)
                remaining = min(deadline, end) - time.monotonic_ns()
                if remaining <= 0:
                    break
                seconds = remaining / 1_000_000_000
                if watcher is None:
                    time.sleep(min(seconds, 0.005 if triggered else 0.25))
                elif select.select([watcher], [], [], min(seconds, 0.1))[0]:
                    os.read(watcher, 65536)
    for fd in fds.values():
        os.close(fd)
    if watcher is not None:
        os.close(watcher)
    if mode == "fixed" and stop_reason == "stop_requested":
        # A fresh, non-periodic read. Never substitute the last tick for a boundary.
        try:
            cpu_start = time.process_time_ns()
            detail = "standard"  # Match the independent end reader at every profile.
            if group_for(pid) == group:
                final = snapshot()
                if group_for(pid) == group:
                    final.update(collector_group=collector_group, reader="periodic_reader",
                                 collector_cpu_ns=time.process_time_ns() - cpu_start,
                                 collector_peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
                    temporary = control / "terminal.tmp"
                    temporary.write_text(json.dumps(final), encoding="utf-8")
                    temporary.replace(control / "terminal.json")
        except (OSError, StopIteration, ValueError):
            pass  # Runner can still launch an independent reader.
    receipt = {
        "detail_interval_ms": detail_period // 1_000_000,
        "samples": count, "collector_cpu_ns": time.process_time_ns(),
        "collector_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        "stop_reason": stop_reason,
    }
    temporary = control / "sampler-receipt.tmp"
    temporary.write_text(json.dumps(receipt), encoding="utf-8")
    temporary.replace(control / "sampler-receipt.json")
"""

def _runner_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return ""


def read_namespace(image: Image, instance: str, pid: int, *,
                   harness_boundary: Literal["start", "end"] | None = None) -> dict[str, Any]:
    raw = docker(
        "run", "--rm", "--pull", "never", "--pid=host", "--cgroupns=host",
        "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--memory", "64m", "--pids-limit", "16",
        "--label", "agent-runtime-toolkits.role=cgroup-reader",
        image.id, "python", "-c", CGROUP_READER, container_id(instance), str(pid), _runner_boot_id(),
        *([harness_boundary] if harness_boundary else []),
    )
    try:
        snapshot = json.loads(raw)
    except ValueError as exc:
        raise DockerError("The cgroup reader returned invalid JSON") from exc
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("files"), dict):
        raise DockerError("The cgroup reader returned an invalid snapshot")
    return snapshot


def start_sampler(
    image: Image, instance: str, pid: int, control: str, interval_ms: int, duration_s: int, run_id: str,
    *, fixed_limits: bool = False, profile: str = "standard",
) -> str:
    # Root without DAC_OVERRIDE cannot write into a bind mount owned by the caller.
    owner = Path(control).stat()
    return container_id(docker(
        "run", "-d", "--pull", "never", "--pid=host", "--cgroupns=host",
        "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--memory", "64m", "--pids-limit", "16",
        "--user", f"{owner.st_uid}:{owner.st_gid}",
        "--label", "agent-runtime-toolkits.role=periodic-reader",
        "--label", f"agent-runtime-toolkits.run={run_id}",
        "--mount", f"type=bind,source={control},target=/control",
        image.id, "python", "-c", CGROUP_READER, container_id(instance), str(pid), _runner_boot_id(),
        str(interval_ms), str(duration_s), *([profile, "fixed"] if fixed_limits else []),
    ))
