"""Passive discovery for the scaffold's doctor command."""

import os
from pathlib import Path
import platform
import shutil
import sys


def discover() -> dict[str, object]:
    is_linux = sys.platform.startswith("linux")
    root = Path(os.sep)
    cgroup_present = is_linux and (root / "sys" / "fs" / "cgroup" / "cgroup.controllers").is_file()
    psi_present = is_linux and all(
        (root / "proc" / "pressure" / metric).is_file() for metric in ("cpu", "memory", "io")
    )
    return {
        "system": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "discovery": "passive",
        "capabilities": {
            "docker_cli_present": shutil.which("docker") is not None,
            "docker_daemon": "unverified",
            "cgroup_v2_files_present": cgroup_present,
            "psi_files_present": psi_present,
            "perf_cli_present": shutil.which("perf") is not None,
            "resource_limits": "unverified",
        },
    }
