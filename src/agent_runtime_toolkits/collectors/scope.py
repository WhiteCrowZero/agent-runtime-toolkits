"""One fresh delegated cgroup per measured component. Never change the parent."""
import time
from pathlib import Path
from uuid import uuid4

from agent_runtime_toolkits.config import ConfigError

ROOT = Path("/sys/fs/cgroup")
ROLES = {"harness", "workload", "tool", "adapter", "user_simulator", "collector"}
LIMITS = {"memory_mib": "memory.max", "swap_mib": "memory.swap.max",
          "cpu_millis": "cpu.max", "pids_max": "pids.max"}


def validate_scope(options):
    if not isinstance(options, dict) or options.keys() - {"parent", *LIMITS}:
        raise ConfigError("Invalid harness_cgroup fields")
    parent = options.get("parent")
    if not isinstance(parent, str) or not Path(parent).is_absolute() or not Path(parent).resolve().is_relative_to(ROOT):
        raise ConfigError("harness_cgroup.parent must be under /sys/fs/cgroup")
    for key in options.keys() & LIMITS.keys():
        if type(options[key]) is not int or options[key] < (0 if key == "swap_mib" else 1):
            raise ConfigError(f"Invalid harness_cgroup.{key}")
    return options


def settings(options):
    limits = {}
    for key in options.keys() & LIMITS.keys():
        value = options[key]
        if key.endswith("_mib"):
            value *= 1024**2
        if key == "cpu_millis":
            value = f"{value * 100} 100000"
        limits[LIMITS[key]] = str(value)
    return limits


def counters(folder):
    data = {"t_mono_ns": time.monotonic_ns(), "missing": {}}
    for name in ("memory.current", "memory.peak", "memory.swap.current", "memory.stat",
                 "memory.events", "cpu.stat", "io.stat", "pids.current", "pids.peak",
                 "memory.pressure", "cpu.pressure", "cgroup.events"):
        try:
            lines = (folder / name).read_text().strip()
            if name in ("memory.stat", "memory.events", "cpu.stat", "cgroup.events"):
                data[name] = {k: int(v) for k, v in (s.split() for s in lines.splitlines())}
            elif name.endswith(".pressure") or name == "io.stat":
                data[name] = lines
            else:
                data[name] = int(lines)
        except (OSError, ValueError) as exc:
            data["missing"][name] = type(exc).__name__
    return data


class ResourceScope:
    def __init__(self, options=None, role="harness"):
        if role not in ROLES:
            raise ConfigError("Unknown component role")
        self.options = validate_scope(options) if options is not None else None
        self.folder = None
        self.report = dict(role=role, scope="process_tree", requested=options, verified=False)

    def wrap(self, command):
        if self.options is None:
            return command
        parent = Path(self.options["parent"]).resolve(strict=True)
        if not parent.is_relative_to(ROOT) or not (parent / "cgroup.controllers").is_file():
            raise ConfigError("Expected a delegated cgroup v2 parent")
        folder = parent / f"art-{self.report['role']}-{uuid4().hex}"
        folder.mkdir()
        self.folder = folder
        self.report.update(scope="cgroup_v2", path=str(folder), effective={})
        for name, value in settings(self.options).items():
            if not (folder / name).is_file():
                raise ConfigError(f"Missing controller file {name}")
            (folder / name).write_text(value)
        for name in LIMITS.values():
            if (folder / name).is_file():
                self.report["effective"][name] = (folder / name).read_text().strip()
        for name, value in settings(self.options).items():
            if self.report["effective"].get(name) != value:
                raise ConfigError(f"Failed to verify {name}")
        self.report["start"] = counters(folder)
        if "memory.current" not in self.report["start"] or "cpu.stat" not in self.report["start"]:
            raise ConfigError("Group accounting requires memory and CPU controllers")
        # exec preserves PID. Join before the program can allocate or fork, without
        # running a Python preexec_fn in a threaded parent. Pass argv verbatim.
        script = 'printf "%s\\n" "$$" > "$1/cgroup.procs" || exit 125; shift; exec "$@"'
        return ["/bin/sh", "-c", script, "art-scope", str(folder), *command]

    def await_join(self, process, timeout=5):
        """Do not let the first tree sample bind to the launcher's old group."""
        if self.folder is None:
            return
        members = self.folder / "cgroup.procs"
        deadline = time.monotonic() + timeout
        while str(process.pid) not in members.read_text().split():
            if process.poll() is not None or time.monotonic() >= deadline:
                raise ConfigError("Component failed to join its resource group before sampling")
            time.sleep(.001)
        self.report["joined_mono_ns"] = time.monotonic_ns()

    def verify(self, pid):
        if self.folder is not None:
            if str(pid) not in (self.folder / "cgroup.procs").read_text().split():
                raise ConfigError("Component did not enter its requested resource group")
            self.report["verified"] = True

    def close(self):
        if self.folder is None:
            return
        folder, self.folder = self.folder, None
        end = self.report["end"] = counters(folder)
        self.report["oom_kill"] = end.get("memory.events", {}).get("oom_kill")
        try:
            folder.rmdir()
        except OSError as exc:
            self.report["cleanup_errno"] = exc.errno
