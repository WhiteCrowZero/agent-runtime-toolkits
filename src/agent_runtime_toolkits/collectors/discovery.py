"""Limit Linux parent lookups without attributing a whole session to the Harness."""

from collections import defaultdict
import os
from pathlib import Path
import sys

import psutil


class _UnsafeScope(Exception):
    pass


def _visible():
    # A changed directory inode also makes a recycled PID a candidate. Inodes
    # are only a hint: attribute processes by parent chain and creation time.
    with os.scandir("/proc") as entries:
        return {int(e.name): e.inode() for e in entries if e.name.isdigit()}


def _members(pid, proc=Path("/proc"), cgroups=Path("/sys/fs/cgroup")):
    lines = (proc / str(pid) / "cgroup").read_text().splitlines()
    name = next((line[3:] for line in lines if line.startswith("0::/")), "")
    if name in ("", "/") or ".." in Path(name).parts:
        raise _UnsafeScope("no_local_group")
    group = cgroups / name.lstrip("/")
    stats = dict(line.split() for line in (group / "cgroup.stat").read_text().splitlines())
    if stats.get("nr_descendants") != "0":
        raise _UnsafeScope("nested_group")
    members = set(map(int, (group / "cgroup.procs").read_bytes().split()))
    if pid not in members or any(member <= 0 for member in members):
        raise _UnsafeScope("inconsistent_membership")
    return name, members


def _descendants(root, candidates):
    # Build a fresh tree every tick. Never cache parentage or a Process by PID.
    by_parent = defaultdict(list)
    for pid in candidates - {root.pid}:
        try:
            process = psutil.Process(pid)
            by_parent[process.ppid()].append(process)
        except psutil.NoSuchProcess:
            continue

    children = []
    pending = [root]
    while pending:
        parent = pending.pop()
        for child in by_parent.pop(parent.pid, []):
            try:
                if child.create_time() >= parent.create_time() and child.is_running():
                    children.append(child)
                    pending.append(child)
            except psutil.NoSuchProcess:
                continue
    return children


class TreeDiscovery:
    """Audit periodically and fall back to psutil on unsafe or unavailable scopes."""

    def __init__(self, root):
        self.root = root
        self.group = None
        self.baseline = {}
        self.previous = set()
        self.audit_at = 0
        self.disabled = None if sys.platform == "linux" else "platform"

    def children(self, now_ns):
        if self.disabled is None:
            try:
                return self._scan(now_ns)
            except _UnsafeScope as exc:
                self.disabled = str(exc)
            except (OSError, ValueError, psutil.Error) as exc:
                self.disabled = type(exc).__name__
        return self.root.children(recursive=True), {"method": "global", "fallback": self.disabled}

    def _scan(self, now_ns):
        pid = self.root.pid
        group, members = _members(pid)
        if self.group is not None and self.group != group:
            raise _UnsafeScope("group_changed")
        self.group = group
        # Listing /proc is cheap compared to opening every PID's stat. Include new
        # PIDs even outside the group and retain previous children across moves.
        visible = _visible()
        if pid not in visible:
            raise _UnsafeScope("root_missing")
        if now_ns >= self.audit_at:
            children = self.root.children(recursive=True)
            self.baseline = visible
            self.audit_at = now_ns + 5_000_000_000
            method = "global_audit"
        else:
            new = {p for p, inode in visible.items() if self.baseline.get(p) != inode}
            candidates = members | self.previous | new
            if len(candidates) > 64:
                raise _UnsafeScope("large_scope")
            children = _descendants(self.root, candidates)
            method = "cgroup_and_new_pids"
        self.previous = {child.pid for child in children}
        info = {"method": method}
        if self.previous - members:
            # Cross-group descendants, zombies and concurrent forks can all cause
            # this. Use unrestricted discovery until a fresh global baseline.
            self.audit_at = 0
            info["reaudit"] = "outside_membership"
        return children, info
