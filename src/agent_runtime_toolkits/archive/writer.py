"""Local writer identity used by recovery to distinguish active and stale archives."""

import os
from pathlib import Path
import platform
import socket
import sys


_PROC = Path(os.sep) / "proc"


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


def _start_ticks(pid: int) -> str | None:
    stat = _read(_PROC / str(pid) / "stat")
    if stat is None:
        return None
    fields = stat.rpartition(") ")[2].split()
    return fields[19] if len(fields) > 19 else None


def _pid_namespace() -> str | None:
    try:
        return os.readlink(_PROC / "self" / "ns" / "pid")
    except OSError:
        return None


def writer_identity() -> dict[str, str | int | None]:
    return {
        "pid": os.getpid(),
        "hostname": socket.gethostname(),
        "platform": platform.system(),
        "boot_id": _read(_PROC / "sys" / "kernel" / "random" / "boot_id") if sys.platform == "linux" else None,
        "pid_start_ticks": _start_ticks(os.getpid()) if sys.platform == "linux" else None,
        "pid_namespace": _pid_namespace() if sys.platform == "linux" else None,
    }


def assess_writer(previous: object) -> tuple[bool, str]:
    current = writer_identity()
    if not isinstance(previous, dict) or (
        previous.get("platform") != "Linux" or current["platform"] != "Linux"
        or previous.get("hostname") != current["hostname"]
        or not previous.get("boot_id") or not current["boot_id"]
        or type(previous.get("pid")) is not int or previous["pid"] <= 0
        or not previous.get("pid_start_ticks")
    ):
        return False, "writer_identity_unverified"
    if previous["boot_id"] != current["boot_id"]:
        return True, "writer_host_rebooted"
    if not previous.get("pid_namespace") or previous["pid_namespace"] != current["pid_namespace"]:
        return False, "writer_pid_namespace_differs"
    current_start = _start_ticks(previous["pid"])
    if current_start == previous["pid_start_ticks"]:
        return False, "writer_still_active"
    if current_start is None and (_PROC / str(previous["pid"])).exists():
        return False, "writer_process_unverified"
    return True, "writer_process_gone"
