"""Optional, bounded Linux kernel observations for one external Harness run."""

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path

import psutil

KINDS = ("fork", "exec", "exit", "oom", "direct_reclaim", "memcg_reclaim", "wait")


def validate_event(row):
    kind = row["kind"]
    if kind not in KINDS or row["scope"] not in ("host", "container"):
        raise ValueError("Unknown kernel event")
    fields = ["t_mono_ns", "pid", "tid"]
    if kind in ("exit", "wait"):
        fields.extend(("wait_count", "wait_ns", "wait_max_ns"))
    if kind in ("direct_reclaim", "memcg_reclaim"):
        fields.extend(("duration_ns", "pages"))
    if any(type(row[k]) is not int or row[k] < 0 for k in fields):
        raise ValueError("Invalid kernel event counters")


def _target(metadata):
    group = metadata["group"]
    pid = metadata["pid"]
    if (metadata.get("runner_daemon_kernel") != "same_boot" or not group.startswith("/")
            or ".." in Path(group).parts or group == "/"
            or "0::" + group not in Path(f"/proc/{pid}/cgroup").read_text().splitlines()):
        raise ValueError("container_not_local")
    return Path("/sys/fs/cgroup", group.lstrip("/")).stat().st_ino


def _threads(pid):
    root = psutil.Process(pid)
    for process in [root, *root.children(recursive=True)]:
        try:
            for thread in process.threads():
                yield f"{process.pid}:{thread.id}"
        except psutil.NoSuchProcess:
            continue


class KernelMonitor:
    def __init__(self, detailed):
        self.report = {"status": "unavailable" if detailed else "disabled",
                       "reason": "no_container" if detailed else "profile"}
        self.process = self.stream = None
        self.early = False

    def start(self, host_pid, metadata):
        helper = os.getenv("ART_EBPF_HELPER", "art-ebpf")
        if not helper:
            self.report.update(status="disabled", reason="configuration")
            return
        command = shutil.which(helper)
        if not command:
            self.report["reason"] = "helper_missing"
            return
        try:
            cg = _target(metadata)
            self.report.update(cgroup_id=cg, reason="startup_failed")
            pid = metadata["pid"]
            args = [command, str(cg), f"{pid}:{pid}", *_threads(host_pid)]
            self.stream = tempfile.TemporaryFile()
            self.process = subprocess.Popen(
                args, stdin=subprocess.PIPE, stdout=self.stream, stderr=subprocess.DEVNULL, process_group=0,
                env={"PATH": os.environ.get("PATH", os.defpath), "LANG": "C"},
            )
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    self.report["reason"] = {3: "load_failed", 6: "attach_failed"}.get(
                        self.process.returncode, "startup_failed")
                    break
                first = os.pread(self.stream.fileno(), 256, 0)
                if b"\n" in first:
                    info = json.loads(first.splitlines()[0])
                    if type(info["ready"]) is not int or info["probes"] != 11:
                        raise ValueError("invalid_header")
                    self.report.update(window_start_ns=info["ready"], probes=info["probes"])
                    self.report.pop("reason")
                    return
                time.sleep(.01)
            else:
                self.report["reason"] = "startup_timeout"
        except (OSError, ValueError, KeyError, TypeError, psutil.Error) as exc:
            self.report["reason"] = "container_not_local" if str(exc) == "container_not_local" else type(exc).__name__
        self._close()

    def _close(self):
        if self.process:
            self.process.stdin.close()
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self.process = None
        if self.stream:
            self.stream.close()
            self.stream = None

    def request_stop(self):
        if self.process:
            self.early = self.process.poll() is not None
            self.process.stdin.close()

    def finish(self, folder):
        if not self.process:
            return
        try:
            code = self.process.wait(timeout=2)
            self.stream.seek(0)
            self.stream.readline()
            path = folder / "resources" / "ebpf.jsonl"
            path.parent.mkdir(exist_ok=True)
            counts = Counter()
            footer = None
            with path.open("xb") as out:
                for line in self.stream:
                    row = json.loads(line)
                    if "end" in row:
                        footer = row
                        break
                    validate_event(row)
                    counts[row["kind"]] += 1
                    out.write(line)
            self.report.update(status="partial", rows=counts.total(), counts=dict(counts),
                               written_bytes=path.stat().st_size, reason="incomplete_stream")
            if not self.early and code == 0 and footer and footer["rows"] == counts.total():
                self.report.update(window_end_ns=footer["end"], lost=footer["lost"],
                                   reader_cpu_us=footer["reader_cpu_us"],
                                   reader_peak_rss_bytes=footer["reader_peak_rss_bytes"])
                if footer["lost"]:
                    self.report["reason"] = "loss"
                else:
                    self.report.update(status="complete")
                    self.report.pop("reason")
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            self.report.update(status="partial", reason=type(exc).__name__)
        finally:
            self._close()
