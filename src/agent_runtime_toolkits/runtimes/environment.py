"""One Docker environment, created by a bridge and adopted by the runner."""
from dataclasses import dataclass
from pathlib import Path
import subprocess

from agent_runtime_toolkits.config import Resources
from agent_runtime_toolkits.runtimes.docker import DockerError, container_id, container_state, docker


@dataclass(frozen=True, slots=True)
class EnvironmentRequest:
    image: str
    cwd: str
    mount: Path | None
    run_id: str
    role: str
    resources: Resources
    allow_internet: bool = False

    @property
    def network(self) -> str:
        return "bridge" if self.allow_internet else "none"

    @property
    def docker_args(self) -> list[str]:
        limits = self.resources
        args = [
            "--pull=never", f"--network={self.network}", "--cpu-period", "100000",
            "--cpu-quota", str(limits.cpu_millis * 100),
            "--memory", f"{limits.memory_mib}m",
            "--memory-swap", f"{limits.memory_mib + limits.swap_mib}m",
            "--pids-limit", str(limits.pids_max),
            "--label", f"agent-runtime-toolkits.run={self.run_id}",
            "--label", f"agent-runtime-toolkits.role={self.role}",
        ]
        if self.allow_internet:
            args.append("--cap-drop=NET_RAW")
        if self.mount:
            args.extend(["--mount", f"type=bind,source={self.mount},target=/workspace"])
        return args

    def find(self) -> list[str]:
        rows = docker("container", "ls", "-aq", "--no-trunc",
                      "--filter", f"label=agent-runtime-toolkits.run={self.run_id}",
                      "--filter", f"label=agent-runtime-toolkits.role={self.role}").splitlines()
        return [container_id(row) for row in rows]

    def acquire(self):
        found = self.find()
        if not found:
            return None
        if len(found) != 1:
            raise DockerError("Multiple task containers carry this run ID")
        state = container_state(found[0])
        pid = state.get("Pid")
        if type(pid) is not int or pid <= 0:
            if state.get("Status") in ("dead", "exited"):
                raise DockerError("Task container exited during startup")
            return None
        return EnvironmentHandle(self, found[0], pid, state.get("StartedAt"))

    def cleanup(self):
        # Re-discover on cancellation, including failures before handoff.
        for owned in self.find():
            docker("container", "rm", "-f", owned)


@dataclass(frozen=True, slots=True)
class EnvironmentHandle:
    request: EnvironmentRequest
    container: str
    pid: int
    started_at: str | None

    def verify_network(self):
        mode = docker("container", "inspect", "--format", "{{.HostConfig.NetworkMode}}", self.container)
        if mode != self.request.network:
            raise DockerError(f"Expected task network {self.request.network}, got {mode}")
        return mode

    def verify(self):
        if self.request.acquire() != self:
            raise DockerError("Task container identity changed during execution")

    def export(self, save_submission, archive):
        self.verify()
        save_submission(self.container, archive)


def export_file(container: str, target: Path, *, source: str | None = None,
                cwd: str | None = None, command: tuple[str, ...] = ()):
    """Stream an untrusted tar or command output to disk. Never unpack it on the host."""
    identifier = container_id(container)
    if source:
        args = ["docker", "cp", f"{identifier}:{source}", "-"]
    elif cwd and command:
        args = ["docker", "exec", "-w", cwd, identifier, *command]
    else:
        raise ValueError("Expected a path or an export command")
    target.parent.mkdir(exist_ok=True, parents=True)
    temp = target.with_suffix(target.suffix + ".partial")
    with temp.open("xb") as stream:
        result = subprocess.run(args, stdout=stream, stderr=subprocess.PIPE, timeout=120 if source else 60)
    if result.returncode:
        raise DockerError(result.stderr.decode(errors="replace"))
    temp.rename(target)
