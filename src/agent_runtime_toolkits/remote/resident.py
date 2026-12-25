"""One serial native process per (Harness, Workload), with a fresh lease per turn."""

import base64
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from ..collectors.scope import ResourceScope, counters
from ..config import ConfigError
from ..edge.gateway import encode
from ..edge import sandbox
from ..edge.runner import HERE, environment, harness
from .frame_bridge import FrameHandler, ThreadingHTTPServer
from .plan import IDLE_TIMEOUT_SECONDS, STARTUP_SECONDS, CLEANUP_SECONDS, execution_seconds, node, request


def snapshot(folder):
    return counters(folder) if folder else {"t_mono_ns": time.monotonic_ns()}


def mark(row):
    return dict(t_mono_ns=row["t_mono_ns"], cpu_us=row.get("cpu.stat", {}).get("usage_usec"),
                memory_bytes=row.get("memory.current"))


def stop(proc, grace=3):
    if proc is None:
        return
    try:
        if proc.stdin:
            proc.stdin.close()
    except BrokenPipeError:
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=3)


class Resident:
    def __init__(self, state, item, restart):
        self.state = state
        self.group = item["harness"], item["workload"]
        self.name = self.group[0]
        self.identity = uuid4().hex
        self.restart = restart
        self.index = 0
        self.proc = self.driver = self.meter = self.relay = None
        self.events = self.original = self.observer = None
        self.scope = ResourceScope({"parent": state["parent"]} if state["parent"] else None)
        self.tmp = tempfile.TemporaryDirectory(dir=state["spool"])
        self.folder = Path(self.tmp.name)
        self.home = self.folder / "home"
        self.home.mkdir(mode=0o700)
        self.stopped = False
        self.previous = None

    def bind(self, item):
        cfg = dict(item["cfg"], session_id=item["run_id"])
        # Some native clients read endpoints once at startup. The listener is
        # stable, but each lease owns its URLs, frame, and monotone frame step.
        if self.relay is None:
            server = self.relay = ThreadingHTTPServer(("127.0.0.1", 0), FrameHandler)
            server.prefix = "/" + secrets.token_hex(32)
            server.timeout_s = IDLE_TIMEOUT_SECONDS
            server.lock = threading.Lock()
            server.route = None
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.relay.route = SimpleNamespace(
            model=urlsplit(cfg["url"] + "/v1/chat/completions"),
            tool=urlsplit(cfg["tool_url"] + "/mcp"),
            frame=cfg.pop("image", None) if cfg.get("current_frame") else None, step=0,
        )
        cfg["url"] = cfg["tool_url"] = f"http://127.0.0.1:{self.relay.server_port}{self.relay.prefix}"
        return cfg

    def start(self, cfg):
        sdk = Path(self.state["root"]) / self.name
        env = environment(self.home)
        env["ART_RESIDENT"] = "1"
        if self.state["node_bin"]:
            env["PATH"] = str(Path(self.state["node_bin"]).parent) + os.pathsep + env["PATH"]
        # No first-task prompt in the process-wide profile or driver state.
        cmd = harness(self.name, sdk, self.home, dict(cfg, prompt="", session_id=None), env)
        self.runtime = dict(filesystem=sandbox.POLICY, path=shutil.which(str(cmd[0]), path=env["PATH"]))
        if self.name == "dsh":
            self.runtime["node_options"] = env["NODE_OPTIONS"]
        cwd = self.home if self.name in ("zeroclaw", "dsh") else sdk
        command = self.scope.wrap(sandbox.confined(cmd, sdk, self.home, env, cwd))
        coll = self.state["collection"]
        self.meter = subprocess.Popen(
            [self.state["meter"], str(self.scope.folder or "-"), str(coll["harness_interval_ms"]),
             str(coll["detail_interval_ms"]), "resident", "0", str(self.observer or "-")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=self.folder, start_new_session=True,
        )
        self.events, write_fd = os.pipe()
        try:
            env.update(ART_PHASE_FD=str(write_fd), ART_REMOTE_IDLE="1")
            io = dict(env=env, stdin=subprocess.PIPE, pass_fds=(write_fd,),
                      stderr=subprocess.DEVNULL, start_new_session=True)
            self.started = mark(snapshot(self.scope.folder))
            self.proc = subprocess.Popen(
                command, cwd=cwd,
                stdout=write_fd if self.name == "zeroclaw" else subprocess.DEVNULL, **io,
            )
            self.scope.await_join(self.proc)
            self.scope.verify(self.proc.pid)
            if self.name == "picoclaw":
                driver = sandbox.confined(["node", HERE / "pico.mjs"], None, self.home, env, self.home)
                self.driver = subprocess.Popen(driver, cwd=self.home, stdout=subprocess.DEVNULL, **io)
        finally:
            os.close(write_fd)
        self.wait(b"R")
        self.previous = self.ready = mark(snapshot(self.scope.folder))

    def wait(self, event):
        # pidfds detect exits even if a native child inherited the phase pipe.
        handles = []
        data = b""
        try:
            for proc in (self.proc, self.driver, self.meter):
                if proc:
                    handles.append(os.pidfd_open(proc.pid))
            while True:
                now = time.monotonic()
                if now >= self.deadline:
                    raise TimeoutError("timeout")
                if now >= self.probe:
                    url = self.state["url"] + "/v1/runs/" + self.state["id"] + "/idle"
                    left = request(url, "POST", {}, self.state["key"], timeout=5)["remaining"]
                    if left <= 0:
                        raise TimeoutError("idle_timeout")
                    self.probe = now + left
                timeout = max(0, min(self.deadline, self.probe) - now)
                readable, _, _ = select.select([self.events, *handles], [], [], timeout)
                if not readable:
                    continue
                if self.events not in readable:
                    raise RuntimeError("native exit")
                if self.name != "zeroclaw":
                    if os.read(self.events, 1) != event:
                        raise RuntimeError("unexpected native event")
                    return
                block = os.read(self.events, 8192)
                if not block:
                    raise RuntimeError("REPL exit")
                data = (data + block)[-8192:]
                if data == b"> " or data.endswith(b"\n> "):
                    if event == b"C" and b"Conversation cleared" not in data:
                        raise RuntimeError("REPL reset not confirmed")
                    return
        finally:
            for fd in handles:
                os.close(fd)

    def send(self, raw):
        stream = (self.driver or self.proc).stdin
        fd = stream.fileno()
        os.set_blocking(fd, False)
        view = memoryview(raw + b"\n")
        while view:
            left = self.deadline - time.monotonic()
            if left <= 0 or not select.select([], [fd], [], left)[1]:
                raise TimeoutError("timeout")
            try:
                view = view[os.write(fd, view):]
            except BlockingIOError:
                continue

    def turn(self, cfg, meter):
        repl = self.name == "zeroclaw"
        if not repl:
            self.send(encode(cfg))
            self.wait(b"S")
        meter["task_submit"] = mark(snapshot(self.scope.folder))
        self.stage = "task"
        self.deadline = time.monotonic() + execution_seconds(self.state["timeout"])
        if repl:
            self.send(" ".join(cfg["prompt"].splitlines()).encode("utf-8"))
        self.wait(b"D")
        meter["task_done"] = mark(snapshot(self.scope.folder))
        self.stage = "shutdown"
        self.deadline = time.monotonic() + CLEANUP_SECONDS
        if repl:
            self.send(b"/new\ny")
        self.wait(b"C")

    def shutdown(self):
        if self.stopped:
            return
        self.stopped = True
        if self.driver:
            stop(self.driver)
            if self.proc.poll() is None:
                sandbox.stop_gateway(self.proc)
        stop(self.proc)
        if self.scope.folder and (self.scope.folder / "cgroup.kill").exists():
            (self.scope.folder / "cgroup.kill").write_text("1", encoding="utf-8")

    def close(self):
        # Each cleanup is independent. A dead driver or a missing temporary
        # file must not skip meter shutdown or leave the next lease unhandled.
        def cleanup(action, *args, **kwargs):
            try:
                action(*args, **kwargs)
            except (OSError, subprocess.SubprocessError) as exc:
                print("Resident cleanup failed:", action.__name__, type(exc).__name__, flush=True)

        cleanup(self.shutdown)
        if self.events is not None:
            cleanup(os.close, self.events)
        if self.relay:
            self.relay.route = None
            cleanup(self.relay.shutdown)
            cleanup(self.relay.server_close)
        cleanup(stop, self.meter)
        cleanup(self.scope.close)
        if self.scope.report.get("cleanup_errno"):
            print("Harness cleanup failed:", self.scope.report["cleanup_errno"], flush=True)
        if self.original:
            cleanup((self.original / "cgroup.procs").write_text, "0", encoding="utf-8")
        if self.observer:
            cleanup(self.observer.rmdir)
        cleanup(self.tmp.cleanup)

    def execute(self, item):
        from .client import failure_code

        self.index += 1
        state = self.state
        started = time.monotonic()
        self.stage = "startup"
        self.deadline = started + STARTUP_SECONDS
        self.probe = started + IDLE_TIMEOUT_SECONDS
        if self.index == 1 and state["parent"]:
            original = Path("/proc/self/cgroup").read_text(encoding="utf-8").strip().split("::")[1]
            self.original = Path("/sys/fs/cgroup") / original.lstrip("/")
            observer = Path(state["parent"]) / ("art-observer-" + self.identity)
            observer.mkdir()
            self.observer = observer
            (self.observer / "cgroup.procs").write_text("0", encoding="utf-8")
        cfg = self.bind(item)
        if self.index == 1:
            self.start(cfg)
        self.scope.verify(self.proc.pid)
        edge_node = node()
        observer_start = snapshot(self.observer)
        before = snapshot(self.scope.folder)
        # counters() timestamps the beginning of a multi-file read. A fast
        # sample taken during that read may predate the initial CPU counter.
        before["t_mono_ns"] = time.monotonic_ns()
        meter = dict(format=1, phase_memory=True, pid=self.proc.pid, exit_code=0, verified=self.scope.report["verified"],
                     start_ns=before["t_mono_ns"], phase_source="repl_prompt_proxy" if self.name == "zeroclaw"
                     else "native_session")
        lifetime = dict(process_id=self.identity, sequence=self.index, restart=self.restart,
                        session_id=item["run_id"], previous=self.previous, session_start=mark(before))
        if self.index == 1:
            lifetime.update(process_start=self.started, harness_ready=self.ready)
        evidence = dict(run_id=item["run_id"], lifetime=lifetime, meter=meter, node=edge_node,
                        runtime=self.runtime, control=state["control"])
        self.meter.stdin.write(b"T")
        self.meter.stdin.flush()
        try:
            self.turn(cfg, meter)
        except (OSError, RuntimeError, ConfigError) as exc:
            meter["exit_code"] = 1
            if isinstance(exc, TimeoutError):
                evidence["timeout_stage"] = self.stage
                evidence["error"] = "idle_timeout" if str(exc) == "idle_timeout" else "timeout"
            if code := failure_code(self.home):
                evidence["native_failure"] = code
        finally:
            self.relay.route = None
        after = snapshot(self.scope.folder)
        meter["end_ns"] = after["t_mono_ns"]
        lifetime["session_closed"] = self.previous = mark(after)
        if self.observer:
            evidence["observer"] = dict(start=observer_start, end=snapshot(self.observer))
        if item["group_end"] or meter["exit_code"]:
            self.shutdown()
            lifetime["process_exit"] = mark(snapshot(self.scope.folder))
            lifetime["returncode"] = self.proc.returncode
        scope = dict(self.scope.report, start=before, end=after, exit_code=meter["exit_code"])
        if self.scope.folder:
            scope["oom_kill"] = (after.get("memory.events", {}).get("oom_kill", 0)
                                 - before.get("memory.events", {}).get("oom_kill", 0))
        evidence.update(scope=scope, clock_end=node())
        self.meter.stdin.write(b"F")
        self.meter.stdin.flush()
        if not select.select([self.meter.stdout], [], [], 10)[0]:
            raise RuntimeError("meter did not finish")
        meter.update(json.loads(os.read(self.meter.stdout.fileno(), 4096)))
        for src, dest in (("fast.bin", "fast.bin"), ("segment.raw", "detail.raw")):
            file = self.folder / src
            if file.is_file():
                evidence[dest] = base64.b64encode(file.read_bytes()).decode("ascii")
                file.unlink()
        return evidence
