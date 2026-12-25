"""Edge dispatch and spooling for per-case and resident native processes."""

import base64
import http.client
import json
import math
import os
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from ..collectors.scope import ResourceScope, counters
from ..config import ConfigError
from ..edge.delegation import delegate, parent_for
from ..edge.gateway import encode
from ..edge import sandbox
from ..edge.runner import HERE, environment, harness
from .calibration import configure
from .storage import replace_file
from .display import progress_line
from .comparison import check_installation
from .plan import (
    ControlBusy, MAX_BODY_BYTES, IDLE_TIMEOUT_SECONDS, FINALIZE_SECONDS, STARTUP_SECONDS, CLEANUP_SECONDS,
    UPLOAD_GRACE_SECONDS, execution_seconds,
    node, request, selected, settings, validate_url,
)


def script(path, cwd, env, command, stdin="/dev/null", stdout="/dev/null"):
    args = ["env", "-i", *(k + "=" + v for k, v in env.items()), *map(str, command)]
    path.write_text(
        f"cd {shlex.quote(str(cwd))} || exit 125\nexec {shlex.join(args)}"
        f" <{shlex.quote(str(stdin))} >{stdout} 2>/dev/null\n"
    )


def start_frames(state, cfg):
    helper = Path(__file__).with_name("frame_bridge.py")
    proc = subprocess.Popen(
        [sys.executable, "-I", "-S", helper, str(os.getpid())], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={}, start_new_session=True,
    )
    state["frame_pid"] = proc.pid
    with proc.stdin, proc.stdout:
        proc.stdin.write(encode(dict(url=cfg["url"], tool_url=cfg["tool_url"], image=cfg.pop("image"),
                                     timeout=IDLE_TIMEOUT_SECONDS, observer=state.get("observer"))))
        proc.stdin.close()
        if not select.select([proc.stdout], [], [], CLEANUP_SECONDS)[0]:
            raise TimeoutError("Frame bridge startup")
        url = proc.stdout.readline().decode().strip()
    if not url.startswith("http://127.0.0.1:"):
        raise ConfigError("ALFWorld frame bridge failed to start")
    cfg["url"] = cfg["tool_url"] = url


def stop_frames(state):
    pid = state.pop("frame_pid", None)
    if pid:
        try:
            if not os.waitpid(pid, os.WNOHANG)[0]:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
        except (ChildProcessError, ProcessLookupError):
            pass


def launch(state, item):
    folder = Path(state["folder"])
    home = folder / "home"
    home.mkdir(mode=0o700)
    name, cfg = item["harness"], item["cfg"]
    sdk = Path(state["root"]) / name
    env = environment(home)
    env["ART_PHASE_FD"] = "3"
    if state.get("node_bin"):
        env["PATH"] = str(Path(state["node_bin"]).parent) + os.pathsep + env["PATH"]
    parent = state["parent"]
    if parent:
        observer = Path(parent) / ("art-observer-" + state["id"])
        observer.mkdir()
        state["observer"] = str(observer)
        state["original"] = "/sys/fs/cgroup" + Path("/proc/self/cgroup").read_text().strip().split("::")[1]
        state["observer_start"] = counters(Path(state["observer"]))
    if cfg.get("current_frame"):
        start_frames(state, cfg)
    cmd = harness(name, sdk, home, cfg, env)
    stdin = "/dev/null"
    if name == "zeroclaw":
        stdin = home / "input"
        prompt = " ".join(cfg["prompt"].splitlines())
        if image := cfg.get("image"):
            prompt += f" [IMAGE:data:{image['mimeType']};base64,{image['data']}]"
        stdin.write_text(prompt + "\n/exit\n")
    if state.get("idle_seconds"):
        os.mkfifo(home / "gate", 0o600)
        if name == "zeroclaw":
            stdin = home / "gate"
    if name == "picoclaw":
        driver = sandbox.confined(["node", HERE / "pico.mjs"], None, home, env, home)
        script(folder / "driver.sh", home, dict(env, ART_REMOTE_IDLE="1"), driver)
    cwd = home if name in ("zeroclaw", "dsh") else sdk
    script(folder / "agent.sh", cwd, env, sandbox.confined(cmd, sdk, home, env, cwd), stdin,
           stdout="&3" if name == "zeroclaw" else "/dev/null")
    state["node"] = node()
    state["harness"] = name
    artifact = Path(cmd[0]) if Path(cmd[0]).is_absolute() else Path(shutil.which(cmd[0], path=env["PATH"]))
    state["runtime"] = {"path": str(artifact), "filesystem": sandbox.POLICY}
    if name == "dsh":
        state["runtime"]["node_options"] = env["NODE_OPTIONS"]
    os.environ["ART_REPL"] = str(int(name == "zeroclaw"))
    coll = state["collection"]
    scope = ResourceScope({"parent": parent} if parent else None)
    scope.wrap(cmd)
    state["scope"] = scope.report
    (folder / "state.json").write_bytes(encode({k: v for k, v in state.items() if k != "key"}))
    fast = coll["harness_interval_ms"] if coll["edge_profile"] != "off" else 0
    slow = coll["detail_interval_ms"] if coll["edge_profile"] == "full" else 0
    if state.get("idle_seconds"):
        subprocess.Popen([sys.executable, "-m", __package__ + ".idle", str(folder)])
    os.environ["ART_IDLE_WINDOW"] = str(IDLE_TIMEOUT_SECONDS + state.get("idle_seconds", 0))
    os.environ["ART_STARTUP_SECONDS"] = str(STARTUP_SECONDS + state.get("idle_seconds", 0))
    os.environ["ART_CLEANUP_SECONDS"] = str(CLEANUP_SECONDS)
    os.environ["ART_GATE_SECONDS"] = str(state.get("idle_seconds", 0))
    os.chdir(folder)
    os.execv(
        state["meter"],
        [
            state["meter"],
            str(scope.folder or "-"),
            str(fast),
            str(slow),
            str(int(name == "picoclaw")),
            str(execution_seconds(state["timeout"])),
            state.get("observer", "-"),
            state.get("original", "-"),
            sys.executable,
            "-m",
            __package__ + ".client",
        ],
    )


# Only fixed bridge codes cross the upload boundary. Do not upload raw stderr.
FAILURE_CODES = {
    "sdk_import", "mcp_discovery", "missing_workload", "mcp_connection", "session_setup",
    "agent_run", "openhands_error", "sdk_timeout", "dsh_error", "startup_timeout",
    "idle_timeout", "channel_error", "turn_error", "iteration_limit",
}


def failure_code(home):
    try:
        fd = os.open(home / "failure.code", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            code = source.read(64).decode("ascii")
    except (OSError, UnicodeError):
        return None
    return code if code in FAILURE_CODES else None


def collect(state):
    folder = Path(state["folder"])
    scope = state["scope"]
    meter = json.loads((folder / "meter.json").read_bytes())
    meter["phase_memory"] = True
    meter["phase_source"] = {
        "zeroclaw": "repl_prompt_proxy", "picoclaw": "websocket", "dsh": "sdk_start_lazy_session",
        "openhands": "conversation", "pi": "session", "oh-my-pi": "session",
    }[state["harness"]]
    if (folder / "submitted").exists():
        meter["task_submit"] = json.loads((folder / "submitted").read_bytes())
    observer = {}
    if state["parent"]:
        observer = {"start": state["observer_start"], "end": counters(Path(state["observer"]))}
        try:
            Path(state["observer"]).rmdir()
        except OSError as exc:
            observer["cleanup_errno"] = exc.errno
        group = ResourceScope()
        group.folder, group.report = Path(scope["path"]), scope
        group.close()
    scope.update(verified=bool(meter["verified"]), exit_code=meter["exit_code"])
    evidence = {
        "run_id": state["id"],
        "scope": scope,
        "observer": observer,
        "meter": meter,
        "node": state["node"],
        "runtime": state["runtime"],
        "clock_end": node(),
        "control": state["control"],
    }
    if meter.get("cancelled") == signal.SIGALRM:
        evidence["error"] = "timeout"
        evidence["timeout_stage"] = meter.get("timeout_stage", "task")
    elif meter.get("idle_failure"):
        evidence["native_failure"] = "idle_timeout" if meter["idle_failure"] == 1 else "idle_control_error"
    elif meter["exit_code"] or meter.get("driver_status"):
        if code := failure_code(folder / "home"):
            evidence["native_failure"] = code
    if (folder / "idle.json").exists():
        evidence["idle"] = json.loads((folder / "idle.json").read_bytes())
    for name in ("fast.bin", "detail.raw"):
        if (folder / name).is_file():
            evidence[name] = base64.b64encode((folder / name).read_bytes()).decode()
    return evidence


def control_exchange(state, route, method, payload, fallback, stopping, **kwargs):
    """Retry only idempotent operations, never the model invocation."""
    failures = 0
    while True:
        try:
            response = request(state["url"] + route, method, payload, state["key"], **kwargs)
            return response, failures >= 3
        except (OSError, http.client.HTTPException, json.JSONDecodeError, ControlBusy) as exc:
            failures += 1
            if stopping() or (fallback is None and failures >= 3):
                raise ConfigError(f"Control request unconfirmed: {exc}. "
                                  f"Check --upload-only {state.get('folder', '')} or resume the batch") from exc
            if failures >= 3:
                # Lost acknowledgments are safe: B checks the same ID first.
                # When B is offline, keep reconnecting with visible backoff.
                route = f"/v1/batches/{state['batch']}/recover"
                method, payload = "POST", fallback
                kwargs["timeout"] = 30
                delay = min(30, 2 ** min(failures - 3, 5))
                print(f"Control {method} {route}: {type(exc).__name__}, "
                      f"reconnecting in {delay}s (failure {failures})", flush=True)
            else:
                delay = 1
            time.sleep(delay)
            if stopping():
                raise ConfigError("Stopped while reconnecting. Check the original batch before resuming") from exc


def upload(state, evidence, *, batch=False, stopping=lambda: False):
    folder = Path(state["folder"]) if state.get("folder") else None
    payload = encode(evidence)
    if folder:
        try:
            replace_file(folder / "pending.json", payload)
        except OSError as exc:
            print("Local evidence write failed, sending from memory:", type(exc).__name__, flush=True)
    oversized = len(payload) > MAX_BODY_BYTES
    if oversized:
        # Retain the original on A, publish only what fits and flag the loss on B.
        reduced = dict(evidence, decode_error=True)
        reduced.pop("detail.raw", None)
        payload = encode(reduced)
        if len(payload) > MAX_BODY_BYTES:
            payload = encode(dict(run_id=state["id"], error=evidence.get("error") or "evidence_too_large",
                                  decode_error=True))
    fallback = None
    if batch:
        fallback = encode(dict(run_id=state["id"], error=evidence.get("error") or "upload_failed",
                               decode_error=True))
    result, compact = control_exchange(
        state, "/v1/runs/" + state["id"] + "/evidence", "PUT", payload, fallback, stopping,
        timeout=state.get("upload_timeout_s") or FINALIZE_SECONDS + UPLOAD_GRACE_SECONDS,
    )
    if result["run_id"] != state["id"]:
        raise ConfigError("Invalid server acknowledgment")
    print(progress_line(result), flush=True)
    if not folder:
        return result
    if (oversized or result.get("status", "").startswith("archive_data:")
            or result.get("status") in ("upload_failed", "lease_expired") or compact):
        print("Original evidence retained for inspection:", folder, flush=True)
        return result
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        print("Acknowledged spool cleanup failed:", folder, type(exc).__name__, flush=True)
    return result


def advance(state):
    from .resident import Resident

    active = None
    previous_group = None
    restarts = 0
    stopping = False
    executing = False

    def interrupt(signum, frame):
        nonlocal stopping
        if stopping:
            return
        stopping = True
        os.write(2, b"\nStopping after control requests finish...\n")
        if executing:
            raise KeyboardInterrupt

    # Finish control requests so a lost /next response cannot orphan a lease.
    previous = signal.signal(signal.SIGINT, interrupt)
    try:
        for item in leases(state, lambda: stopping):
            group = item["harness"], item["workload"]
            if active and (active.group != group or active.proc.poll() is not None
                           or (active.driver and active.driver.poll() is not None)
                           or active.meter.poll() is not None):
                active.close()
                active = None
            try:
                folder = Path(tempfile.mkdtemp(dir=state["spool"]))
            except OSError as exc:
                if active:
                    active.close()
                    active = None
                state.update(id=item["run_id"], folder=None, upload_timeout_s=item.get("upload_timeout_s"))
                upload(state, dict(run_id=state["id"], error="spool:" + type(exc).__name__),
                       batch=True, stopping=lambda: stopping)
                continue
            # execv resumes the client with the previous isolated lease's state.
            for key in ("observer", "observer_start", "original", "scope", "runtime", "frame_pid"):
                state.pop(key, None)
            state.update(id=item["run_id"], folder=str(folder), upload_timeout_s=item.get("upload_timeout_s"))
            try:
                executing = True
                if stopping:
                    raise KeyboardInterrupt
                for route in ("url", "tool_url"):
                    validate_url(item["cfg"][route], state["experiment"], True)
                if item["lifecycle"] == "isolated":
                    launch(state, item)  # replaces this process
                if not active:
                    restarts = restarts + 1 if previous_group == group else 0
                    previous_group = group
                    active = Resident(state, item, restarts)
                evidence = active.execute(item)
            except (KeyboardInterrupt, OSError, ValueError, KeyError, TypeError, RuntimeError,
                    IndexError, AttributeError, subprocess.SubprocessError) as exc:
                stop_frames(state)
                if state.get("observer"):
                    try:
                        Path(state["observer"]).rmdir()
                    except OSError:
                        pass
                if "cwd" in state:
                    os.chdir(state["cwd"])
                if state.get("scope", {}).get("path"):
                    try:
                        Path(state["scope"]["path"]).rmdir()
                    except OSError:
                        pass
                error = "interrupted" if isinstance(exc, KeyboardInterrupt) else "launch:" + type(exc).__name__
                if isinstance(exc, TimeoutError):
                    error = "idle_timeout" if str(exc) == "idle_timeout" else "timeout"
                evidence = {"run_id": state["id"], "error": error}
                if active:
                    evidence["attempt"] = dict(process_id=active.identity, restart=restarts, sequence=active.index)
            finally:
                executing = False
            if active and (active.stopped or evidence.get("error")):
                active.close()
                active = None
            try:
                (folder / "state.json").write_bytes(encode({k: v for k, v in state.items() if k != "key"}))
            except OSError as exc:
                print("Spool state unavailable:", type(exc).__name__, flush=True)
            result = upload(state, evidence, batch=True, stopping=lambda: stopping)
            if active and result["execution_status"] != "completed":
                active.close()
                active = None
            if evidence.get("error") == "interrupted":
                return 130
        return 130 if stopping else state.pop("exit_status")
    finally:
        try:
            if active:
                active.close()
        finally:
            signal.signal(signal.SIGINT, previous)


def leases(state, stopping):
    while not stopping():
        begin = time.monotonic_ns()
        token = uuid4().hex
        payload = encode({"dispatch_id": token})
        item, _ = control_exchange(
            state, "/v1/batches/" + state["batch"] + "/next", "POST", payload,
            payload, stopping,
        )
        state["control"] = {
            "start_ns": begin,
            "end_ns": time.monotonic_ns(),
            "operation": "next",
            "request_bytes": len(payload),
            "response_bytes": len(encode(item)),
        }
        if item.get("complete"):
            print(f"Completed: {item['completed']}  Failed: {item['failed']}  Pending: {item['pending']}", flush=True)
            if item["paused"]:
                print("Provider configuration error, remaining cases paused", flush=True)
            state["exit_status"] = int(not item["ok"])
            return
        print(f"[{item['position']}/{item['total']}]", end=" ", flush=True)
        if "failed" in item:
            print(progress_line(item["failed"]), flush=True)
            continue
        yield item


def batch_label(output, config):
    return str(output) if output else config.stem


def run(args, argv):
    cfg = settings(args)
    exp = cfg["experiment"]
    if args.upload_only:
        spool = Path(cfg["deployment"]["edge"]["spool"]).resolve()
        folder = args.upload_only.resolve(strict=True)
        if folder.parent != spool or not folder.name.startswith("tmp"):
            raise ConfigError("Invalid spool folder")
        pending = json.loads((folder / "pending.json").read_bytes())
        state = json.loads((folder / "state.json").read_bytes())
        if state["folder"] != str(folder) or state["url"] != exp["control_url"]:
            raise ConfigError("Spool does not belong to this controller")
        state["key"] = cfg["control_key"]
        upload(state, pending)
        return 0
    if args.idle_seconds and args.diagnostic_root_pid:
        raise ConfigError("Idle probes require cgroups")
    if args.limit is not None and args.limit < 1:
        raise ConfigError("--limit must be positive")
    if args.diagnostic_root_pid and (args.live or exp["deployment"] != "local_http"):
        raise ConfigError("Root PID diagnostics are local fixed-only")
    if (
        args.budget
        or args.profile != "standard"
        or (args.timeout is not None and not 0 < args.timeout < float("inf"))
    ):
        raise ConfigError("Use TOML collection settings, positive timeout and no v5 budget")
    resolved = configure(cfg["base"], args.control)
    node_bin = None
    if "comparison" in resolved:
        if args.harness == []:
            raise ConfigError("Empty Harness selection")
        names = selected(args.harness or "all", resolved["harnesses"])
        node_bin = check_installation(Path(cfg["deployment"]["edge"]["harness_root"]).resolve(), names)
        print("Controlled:", json.dumps(resolved["comparison"], sort_keys=True), flush=True)
    url = exp["control_url"]
    body = {
        "base": cfg["base"],
        "preview": args.plan_only,
        "control_group": args.control,
        "lifecycle": args.lifecycle,
        "idle_seconds": args.idle_seconds,
        "harness": args.harness,
        "workload": args.workload,
        "task": args.task,
        "timeout_s": execution_seconds(args.timeout),
        "label": str(args.output or ""),
        "resume": args.resume,
        "limit": args.limit,
        "retry_failed": args.retry_failed,
    }
    if args.plan_only:
        preview = request(url + "/v1/batches", "POST", body, cfg["control_key"])
        print(f"Lifecycle: {args.lifecycle or 'isolated'}  Execution limit: {body['timeout_s']}s")
        print(f"Harnesses: {preview['harnesses']}  Total: {preview['count']}  "
              f"Ready: {preview['executable']}  Blocked: {preview['blocked']}")
        print(f"{'Workload':<22} {'Total':>6} {'Ready':>6} {'Blocked':>8} {'LLM judge tasks':>16}")
        for name, stats in preview["workloads"].items():
            print(f"{name:<22} {stats['total']:>6} {stats['ready']:>6} {stats['blocked']:>8} "
                  f"{stats.get('llm_judge_tasks', '-'):>16}")
            for reason in stats["reasons"]:
                print("  " + reason)
            for warning, tasks in stats.get("warnings", {}).items():
                print(f"  Warning ({len(tasks)} tasks): {warning}. Example: {tasks[0]}")
        return 0
    body["label"] = batch_label(args.output, args.config)
    if not args.diagnostic_root_pid and not os.getenv("ART_CGROUP_PARENT"):
        return delegate(argv)
    parent = parent_for(args.diagnostic_root_pid, args.live)
    sandbox.preflight()
    deployment = cfg["deployment"]["edge"]
    spool = Path(deployment["spool"]).resolve()
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    source = Path(__file__).with_name("meter.c")
    meter = spool / f"meter-{source.stat().st_mtime_ns}"
    if not meter.exists():
        subprocess.run(["cc", "-O2", "-pthread", source, "-o", meter], check=True)
    for role, address in cfg["base"]["routes"].items():
        if (
            role not in ("model", "control")
            and args.workload
            and role not in args.workload
            and "all" not in args.workload
        ):
            continue
        response = request(address.removesuffix("/v1") + "/v1/capabilities")
        if response["role"] != role or response["version"] != 7 or response["mode"] != cfg["base"]["mode"]:
            raise ConfigError("Remote capability mismatch")
    print("Output label:", body["label"], flush=True)
    start = request(url + "/v1/batches/continue", "POST", body, cfg["control_key"], timeout=1800)
    if invalid := start.get("invalid_archives"):
        print(f"Invalid archives skipped: {len(invalid)}. Inspect before --retry-failed:", *invalid[:10], flush=True)
    print(f"Total: {start['count']}  Completed: {start['completed']}  "
          f"Failed: {start['failed']}  Pending: {start['pending']}  This run: {start['scheduled']}", flush=True)
    return advance(
        {
            "batch": start["session_id"],
            "node_bin": node_bin,
            "url": url,
            "key": cfg["control_key"],
            "experiment": exp,
            "collection": resolved["collection"],
            "root": str(Path(deployment["harness_root"]).resolve()),
            "cwd": os.getcwd(),
            "parent": parent,
            "meter": str(meter),
            "spool": str(spool),
            "timeout": execution_seconds(args.timeout),
            "idle_seconds": args.idle_seconds,
        }
    )


def check_idle(state):
    # The meter decodes 10 as expired and 11..210 as a delay in three-second
    # units. A failed probe must never be interpreted as an idle timeout.
    url = state["url"] + "/v1/runs/" + state["id"] + "/idle"
    for attempt in range(3):
        try:
            left = request(url, "POST", {}, state["key"], timeout=5)["remaining"]
            return 10 + min(200, math.ceil(left / 3))
        except (OSError, ConfigError):
            if attempt < 2:
                time.sleep(1)
    return 1


if __name__ == "__main__":
    state = json.loads(Path("state.json").read_bytes())
    os.chdir(state["cwd"])
    state["key"] = Path(state["experiment"]["control_key_file"]).read_text().strip()
    if sys.argv[1:] == ["--check-idle"]:
        sys.exit(check_idle(state))
    stop_frames(state)
    failure = os.environ.pop("ART_METER_FAILURE", None)
    if failure == "restore_cgroup" and state.get("original"):
        try:
            (Path(state["original"]) / "cgroup.procs").write_text("0", encoding="utf-8")
        except OSError as exc:
            print("Observer cgroup restore failed:", type(exc).__name__, flush=True)
    try:
        evidence = collect(state)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, IndexError,
            AttributeError, subprocess.SubprocessError) as exc:
        evidence = {"run_id": state["id"], "error": "collection:" + type(exc).__name__}
        for path in (state.get("observer"), state.get("scope", {}).get("path")):
            if path:
                try:
                    Path(path).rmdir()
                except OSError:
                    pass
    if failure:
        evidence.update(error="collection:" + failure, decode_error=True)
    try:
        interrupted = evidence.get("meter", {}).get("cancelled") in (2, 15)
        if interrupted:
            evidence["error"] = "interrupted"
        upload(state, evidence, batch=True)
        if interrupted:
            sys.exit(130)
        sys.exit(advance(state))
    except (OSError, ConfigError) as exc:
        sys.exit(f"Control request failed for batch {state['batch']}: {exc}")
