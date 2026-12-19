"""Limit Linux parent lookups without attributing a whole session to the Harness."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import time

import psutil


class _UnsafeScope(Exception):
    pass


def _visible():
    # A changed directory inode also makes a recycled PID a candidate. Inodes
    # are only a hint: attribute processes by parent chain and creation time.
    with os.scandir("/proc") as entries:
        return {int(e.name): e.inode() for e in entries if e.name.isdigit()}


def _members(pid, proc=Path("/proc"), cgroups=Path("/sys/fs/cgroup")):
    lines = (proc / str(pid) / "cgroup").read_text(encoding="utf-8").splitlines()
    name = next((line[3:] for line in lines if line.startswith("0::/")), "")
    if name in ("", "/") or ".." in Path(name).parts:
        raise _UnsafeScope("no_local_group")
    group = cgroups / name.lstrip("/")
    stats = dict(line.split() for line in (group / "cgroup.stat").read_text(encoding="ascii").splitlines())
    if stats.get("nr_descendants") != "0":
        raise _UnsafeScope("nested_group")
    members = set(map(int, (group / "cgroup.procs").read_bytes().split()))
    if pid not in members or any(member <= 0 for member in members):
        raise _UnsafeScope("inconsistent_membership")
    return name, members


def _parent_pid(pid):
    # Filter unrelated session members before constructing expensive psutil objects.
    with open(f"/proc/{pid}/stat", "rb") as stream:
        tail = stream.read().rpartition(b") ")[2].split(None, 2)
    if len(tail) < 2:
        raise ValueError("invalid process stat")
    return int(tail[1])


def _descendants(root, candidates):
    # Build a fresh tree every tick. Never cache parentage or a Process by PID.
    by_parent = defaultdict(list)
    for pid in candidates - {root.pid}:
        try:
            by_parent[_parent_pid(pid)].append(pid)
        except (FileNotFoundError, ProcessLookupError):
            continue

    children = []
    pending = [root]
    while pending:
        parent = pending.pop()
        for pid in by_parent.pop(parent.pid, []):
            try:
                child = psutil.Process(pid)
                if child.ppid() == parent.pid and child.create_time() >= parent.create_time() and child.is_running():
                    children.append(child)
                    pending.append(child)
            except psutil.NoSuchProcess:
                continue
    return children


class TreeDiscovery:
    """Audit periodically and fall back to psutil on unsafe or unavailable scopes."""

    def __init__(self, root, stats=None, delegated=None):
        self.delegated = delegated
        self.root = root
        self.group = None
        self.baseline = None
        self.previous = set()
        self.outside = set()
        self.audit_at = 0
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="art-audit")
        self.pending = None
        self.stats = stats if stats is not None else {}
        self.stats.update(count=0, failures=0, cpu_ns=0, duration_ns=0, max_duration_ns=0)
        self.disabled = None if sys.platform == "linux" else "platform"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        # Wait only after sampling ends. The worker never writes the archive.
        self.pool.shutdown(wait=True, cancel_futures=True)

    def _audit(self, pid, created):
        start = time.monotonic_ns()
        cpu = time.thread_time_ns()
        try:
            # A separate handle avoids sharing psutil's oneshot cache across threads.
            root = psutil.Process(pid)
            if root.create_time() != created:
                raise psutil.NoSuchProcess(pid)
            return {child.pid for child in root.children(recursive=True)}
        except (OSError, ValueError, psutil.Error):
            self.stats["failures"] += 1
            raise
        finally:
            elapsed = time.monotonic_ns() - start
            self.stats["cpu_ns"] += time.thread_time_ns() - cpu
            self.stats["duration_ns"] += elapsed
            self.stats["max_duration_ns"] = max(self.stats["max_duration_ns"], elapsed)
            self.stats["count"] += 1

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
        if self.delegated is not None:
            # Only use this shortcut for a fresh, verified leaf. Group totals
            # include orphans, but the tree still requires a live parent chain.
            if self.delegated != Path("/sys/fs/cgroup") / group.lstrip("/"):
                raise _UnsafeScope("group_changed")
            return _descendants(self.root, members), {"method": "delegated_leaf"}
        if self.group is not None and self.group != group:
            raise _UnsafeScope("group_changed")
        self.group = group
        # Listing /proc is cheap compared to opening every PID's stat. Include new
        # PIDs even outside the group and retain previous children across moves.
        visible = _visible()
        if pid not in visible:
            raise _UnsafeScope("root_missing")
        info = {"method": "cgroup_and_new_pids"}
        if self.baseline is None:
            self.baseline = visible
        if self.pending is not None and self.pending.done():
            # The audit only supplies candidates. Recheck parentage and liveness
            # at this tick, including processes born while the audit was running.
            self.previous.update(self.pending.result())
            self.baseline = self.audit_baseline
            self.pending = None
            info["audit_applied"] = True
        if self.pending is None and now_ns >= self.audit_at:
            self.audit_baseline = visible
            self.pending = self.pool.submit(self._audit, pid, self.root.create_time())
            self.audit_at = now_ns + 5_000_000_000
            info["audit_started"] = True
        new = {p for p, inode in visible.items() if self.baseline.get(p) != inode}
        candidates = members | self.previous | new
        if len(candidates) > 64:
            raise _UnsafeScope("large_scope")
        children = _descendants(self.root, candidates)
        self.previous = {child.pid for child in children}
        outside = self.previous - members
        if outside - self.outside:
            # A persistent cross-group child should not trigger a scan every tick.
            self.audit_at = 0
            info["reaudit"] = "outside_membership"
        self.outside = outside
        return children, info
