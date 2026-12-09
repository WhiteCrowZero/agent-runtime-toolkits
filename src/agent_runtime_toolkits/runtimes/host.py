"""Unmetered host process used only by the smoke test."""

from pathlib import Path
import subprocess


def run_smoke_process(
    command: tuple[str, ...], workdir: Path, timeout_s: int
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        command, cwd=workdir, capture_output=True, timeout=timeout_s, check=False,
    )
