"""Safely close archives that have no live writer or measured instance."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.archive.writer import assess_writer
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.runtimes.docker import DockerError, docker


def _candidate_archives(data_root: Path):
    if not data_root.is_dir():
        return
    for experiment in sorted(data_root.iterdir()):
        if not experiment.is_dir() or experiment.is_symlink():
            continue
        for run in sorted(experiment.iterdir()):
            if run.is_dir() and not run.is_symlink() and (run / "manifest.json").is_file():
                yield f"{experiment.name}/{run.name}"


def _can_recover(archive: RunArchive, manifest: dict[str, Any]) -> tuple[bool, str]:
    safe, reason = assess_writer(manifest.get("writer"))
    if not safe or manifest.get("backend") == "host":
        return safe, reason
    if manifest.get("backend") != "docker" or not manifest.get("daemon_id"):
        return False, "runtime_ownership_unverified"
    try:
        if docker("info", "--format", "{{.ID}}") != manifest["daemon_id"]:
            return False, "docker_daemon_differs"
        running = docker(
            "container", "ls", "--filter", f"label=agent-runtime-toolkits.run={archive.run_id}",
            "--format", "{{.ID}}",
        )
    except DockerError:
        return False, "docker_ownership_unverified"
    return (False, "owned_container_running") if running else (True, reason)


def _seal_interrupted(archive: RunArchive, manifest: dict[str, Any], reason: str) -> None:
    for name in ("config.resolved.json", "inputs.json", "environment.json"):
        if not archive.path.joinpath(name).is_file():
            archive.write_json(name, {"availability": "missing", "reason": "interrupted_before_write"})
    previous_result = archive.path / "result.json"
    if previous_result.is_file():
        archive.write_bytes("recovery/previous-result.json", archive._file("result.json").read_bytes())
    archive.write_json("recovery/decision.json", {
        "reason": reason,
        "prior_lifecycle": manifest["lifecycle"],
        "recovered_at_utc": datetime.now(timezone.utc).isoformat(),
    })
    archive.write_json("result.json", {
        "execution_status": "interrupted",
        "validation_status": "not_run",
        "collection_status": "partial",
        "replay_status": "not_applicable",
        "launched": manifest["lifecycle"] == "running" or "running" in manifest.get("phase_times", {}),
        "exit_code": None,
        "signal": None,
        "errors": [reason],
        "flags": {"measurement_eligible": False, "recovered": True},
    })
    artifacts = tuple(
        path.relative_to(archive.path).as_posix()
        for path in archive.path.rglob("*")
        if path.is_file() and path.relative_to(archive.path).as_posix() not in {"manifest.json", "checksums.sha256"}
    )
    archive.seal(artifacts, {"reason": "interrupted"})


def _apply_recovery(archive: RunArchive) -> tuple[bool, str]:
    import fcntl

    lock = archive._file("recovery/lock")
    lock.parent.mkdir(exist_ok=True)
    with lock.open("ab") as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False, "recovery_already_running"
        manifest = archive._manifest()
        if manifest["lifecycle"] == "sealed":
            return False, "run_already_sealed"
        safe, reason = _can_recover(archive, manifest)
        if safe:
            _seal_interrupted(archive, manifest, reason)
        return safe, reason


def recover(data_root: Path, *, apply: bool) -> list[dict[str, Any]]:
    decisions = []
    for reference in _candidate_archives(data_root):
        try:
            archive = RunArchive.open(data_root, reference)
            manifest = archive._manifest()
            if manifest["lifecycle"] == "sealed":
                continue
            safe, reason = _can_recover(archive, manifest)
            if safe and apply:
                safe, reason = _apply_recovery(archive)
            decisions.append({
                "reference": reference, "eligible": safe, "reason": reason, "applied": safe and apply,
            })
        except (ArchiveError, ConfigError, OSError, ValueError) as exc:
            decisions.append({"reference": reference, "eligible": False, "reason": str(exc), "applied": False})
    return decisions
