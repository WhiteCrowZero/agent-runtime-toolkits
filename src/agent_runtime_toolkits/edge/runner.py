"""Serial Cartesian product of isolated native SDKs and workload processes."""
from contextlib import contextmanager
from itertools import product
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

from agent_runtime_toolkits.archive.harness_layout import VERSION
from agent_runtime_toolkits.collectors.scope import ResourceScope
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.edge.model import MAX_RETRIES, load_model
from .delegation import delegate, parent_for
from .gateway import Gateway, encode
from ..workloads import REGISTRY as WORKLOADS
from . import native, sandbox
from .collection import Capture

HERE = Path(__file__).resolve().parent
HARNESSES = ("pi", "openhands", "dsh", "oh-my-pi", "zeroclaw", "picoclaw")
SCHEMA = {"type": "object", "properties": {"action": {"type": "string"}},
          "required": ["action"], "additionalProperties": False}


def harness(name, source, home, cfg, env):
    if name == "dsh" and "dsh" not in cfg:
        cfg = dict(cfg, dsh=native.dsh_settings())
    # Only the toolkit launchers below consume this one-shot file.
    if name in ("pi", "oh-my-pi", "dsh") or (name == "openhands" and not env.get("ART_RESIDENT")):
        (home / "bridge.json").write_bytes(encode(cfg))
    if name == "picoclaw":
        return native.pico(source, home, cfg, env)
    if name == "dsh":
        return native.dsh(source, home, cfg, env)
    if name == "zeroclaw":
        return native.zero(source, home, cfg, env)
    if name == "pi":
        env.update(ART_PI_KEY="local", PI_OFFLINE="1", PI_CODING_AGENT_DIR=str(home / "pi"))
        return ["node", "--import", "tsx", HERE / "bridge.mjs", name]
    if name == "oh-my-pi":
        env.update(OPENAI_API_KEY="local", OMP_DISABLE_UPDATE_CHECK="1")
        bun = source / "bin/bun"
        return [bun if bun.exists() else "bun", HERE / "bridge.mjs", name]
    if name == "openhands":
        return [source / ".venv/bin/python", HERE / "bridge.py"]
    raise ConfigError(f"Unknown Harness: {name}")


def environment(home):
    return dict(HOME=str(home), TMPDIR=str(home), PATH=os.environ["PATH"], LANG="C.UTF-8",
                HF_HUB_OFFLINE="1", LITELLM_LOCAL_MODEL_COST_MAP="True", DO_NOT_TRACK="1",
                PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", PYTHONNOUSERSITE="1", NO_PROXY="127.0.0.1,localhost")


def terminate(process):
    if process.stdin and not process.stdin.closed:
        try:
            process.stdin.close()
        except BrokenPipeError:
            pass
    if process.poll() is None:
        try:
            process.wait(timeout=12 if process.stdout else 2)
        except subprocess.TimeoutExpired:
            pass
    try:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    if process.stdout:
        process.stdout.close()


@contextmanager
def measured(role, cmd, cwd, env, capture, result):
    parent = capture.parent
    scope = ResourceScope({"parent": parent} if parent else None, role)
    receipt = result[role + "_resources"] = scope.report
    folder = capture.path
    process = None
    with (folder / (role + ".log")).open("wb") as log:
        try:
            worker = role == "workload"
            process = subprocess.Popen(scope.wrap(cmd), cwd=cwd, env=env, start_new_session=True,
                                       stdin=subprocess.PIPE if worker or result["harness"] == "zeroclaw" else subprocess.DEVNULL,
                                       stdout=subprocess.PIPE if worker else log, stderr=log)
            scope.await_join(process)
            scope.verify(process.pid)
            if not scope.folder:
                receipt["scope"] = "root_pid"
            capture.parents[role] = (process.pid, scope.folder)
            if worker:
                capture.workload.start_processes(process.pid, scope.folder, capture.session.instance,
                                                 capture.resources / "workload.jsonl",
                                                 capture.resources / "workload-host-samples.jsonl", workload=True)
                yield process
            else:
                capture.session.start_host(process.pid, scope.folder)
                with capture.runner.span("release"):
                    pass
                with capture.runner.span("harness"), capture.runner.span("episode", episode_id=1):
                    yield process
        finally:
            # Once the task has ended, never interrupt cleanup with its alarm.
            signal.setitimer(signal.ITIMER_REAL, 0)
            try:
                if role == "harness" and capture.session.host_pid:
                    capture.session.finish()
                    capture.end = time.monotonic_ns()
            finally:
                try:
                    if process:
                        terminate(process)
                        receipt["exit_code"] = process.returncode
                finally:
                    try:
                        if worker and capture.workload.start_ns is not None:
                            capture.workload.finish()
                    finally:
                        scope.close()
            if receipt.get("error") or receipt.get("cleanup_errno"):
                capture.errors.append(role + "_resource_error")


def timeout_handler(*args):
    raise TimeoutError("Task time exhausted")


def run(root, output, case, name, workload, index, args, model, key):
    parent = parent_for(args.diagnostic_root_pid, model is not None)
    capture = Capture(output, case, name, args.profile, parent)
    folder = capture.path
    result = dict(reference=capture.archive.reference, profile=args.profile, compaction_enabled=True, harness=name, workload=workload, index=index, ok=False,
                  mode="live" if model else "fixed_sse", model=model.name if model else "gpt-4o",
                  scope="cgroup_v2" if parent else "root_pid", benchmark_scored=False, timeout_s=args.timeout, budget_usd=args.budget,
                  start_ns=time.monotonic_ns(), interval_ms=200, retries=MAX_RETRIES)
    directory = "alfworld/visual" if workload == "alfworld-visual" else workload
    source = root / "workloads" / directory
    sdk = root / "harnesses" / name
    if name == "dsh":
        result["dsh_profile"] = native.DSH_PROFILE
    gateway = None
    previous = signal.signal(signal.SIGALRM, timeout_handler)
    try:
        timeout = args.timeout or 900
        result["timeout_source"] = "cli" if args.timeout else "default"
        deadline = time.monotonic() + timeout if timeout else None
        if timeout:
            signal.setitimer(signal.ITIMER_REAL, timeout)
        with tempfile.TemporaryDirectory() as tmp:
            worker_home = Path(tmp) / "worker"
            worker_home.mkdir()
            # The historical integration runner shares the v7 worker pipe. Both
            # ends used to wait for the other side to send the first message.
            adapter = WORKLOADS[workload]
            scenes = adapter.catalog(source, adapter.SETS[0], {})
            scene = next(row for number, row in enumerate(scenes, 1) if number == int(index))
            cmd = [source / ".venv/bin/python", HERE / "worker.py", workload]
            worker_env = environment(worker_home)
            if workload == "alfworld-visual":
                worker_env.update(DISPLAY=os.getenv("DISPLAY", ""), LIBGL_ALWAYS_SOFTWARE="1")
                if os.getenv("XAUTHORITY"):
                    worker_env["XAUTHORITY"] = os.environ["XAUTHORITY"]
                if (source.parent / "display").exists():
                    worker_env["LD_LIBRARY_PATH"] = str(source.parent / "display")
            with measured("workload", cmd, source, worker_env, capture, result) as worker:
                context = dict(scene=scene, seed=42, trial=1, harness=name, model=result["model"],
                               run_id=folder.name, model_mode=result["mode"])
                worker.stdin.write(encode(dict(op="open", context=context)) + b"\n")
                worker.stdin.flush()
                line = worker.stdout.readline()
                if not line:
                    raise RuntimeError("Workload failed during initialization, see workload.log")
                spec = json.loads(line)
                action = spec["fixture"]
                result["task"] = spec["task"]
                gateway = Gateway(capture, worker, action, model, key, args.budget, deadline)
                thread = threading.Thread(target=gateway.serve_forever, args=(.05,))
                thread.start()
                try:
                    home = Path(tmp) / "sdk"
                    home.mkdir()
                    cfg = dict(url=gateway.url, model=result["model"], schema=SCHEMA,
                               provider_protocol=model.protocol if model else "openai",
                               description="Perform the workload action. Allowed action: " + action,
                               prompt=f"Use the workload tool with action '{action}'. Report its result and finish.")
                    env = environment(home)
                    gateway.tool_spec = dict(name="workload", description=cfg["description"], inputSchema=SCHEMA)
                    command = harness(name, sdk, home, cfg, env)
                    cwd = home if name in ("dsh", "zeroclaw") else sdk
                    command = sandbox.confined(command, sdk, home, env, cwd)
                    with measured("harness", command, cwd, env, capture, result) as agent:
                        if name == "picoclaw":
                            with (folder / "client.log").open("wb") as out:
                                driver = sandbox.confined(["node", HERE / "pico.mjs"], None, home, env, home)
                                client = subprocess.Popen(driver, cwd=home, env=env,
                                                          stdout=out, stderr=out, start_new_session=True)
                                try:
                                    while client.poll() is None:
                                        if gateway.failure or agent.poll() is not None:
                                            raise RuntimeError(gateway.failure or "Gateway stopped")
                                        time.sleep(.05)
                                    if client.returncode or not gateway.finished:
                                        raise RuntimeError("Pico channel failed")
                                finally:
                                    terminate(client)
                            sandbox.stop_gateway(agent)
                        if name == "zeroclaw":
                            agent.stdin.write((cfg["prompt"] + "\n/exit\n").encode())
                            agent.stdin.close()
                        while agent.poll() is None:
                            if gateway.failure:
                                raise RuntimeError(gateway.failure)
                            try:
                                agent.wait(timeout=.1)
                            except subprocess.TimeoutExpired:
                                pass
                        if agent.returncode:
                            raise RuntimeError(f"Harness exit {agent.returncode}")
                finally:
                    gateway.shutdown()
                    thread.join()
                    gateway.server_close()
                if not gateway.finished or gateway.failure or gateway.markers:
                    raise RuntimeError(gateway.failure or "Missing tool execution or feedback")
        for role in ("workload", "harness"):
            report = result[role + "_resources"]
            if report.get("error") or report.get("cleanup_errno") or report["exit_code"]:
                raise RuntimeError(f"Check {role} collection/exit")
        result["ok"] = True
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if gateway:
            result.update(turns=gateway.turns, calls=gateway.calls, feedback=gateway.feedback,
                          estimated_usd=gateway.cost if gateway.cost_known else None, gateway_error=gateway.failure)
        result["end_ns"] = time.monotonic_ns()
        try:
            capture.finalize(result)
        except Exception as exc:
            result.update(ok=False, error=f"Archive: {type(exc).__name__}: {exc}", collection_status="incomplete")
            (folder / "archive-error.json").write_bytes(encode(result))
    return result


def add_cli(commands):
    parser = commands.add_parser("edge", help="Execute a remote native benchmark plan")
    from argparse import SUPPRESS
    from ..remote.calibration import CONTROLS
    parser.add_argument("--config", type=Path, help="Shared native experiment TOML")
    parser.add_argument("--lifecycle", choices=("resident", "isolated"),
                        help="One native process per task (default) or per Harness/Workload")
    parser.add_argument("--idle-seconds", type=int, default=0, help="Wait at a calibration input gate")
    parser.add_argument("--control", choices=tuple(CONTROLS), help="Fixed-response calibration group")
    parser.add_argument("--model")
    parser.add_argument("--upload-only", type=Path)
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--harness", nargs="+", choices=(*HARNESSES, "all"))
    parser.add_argument("--workload", nargs="+", choices=(*WORKLOADS, "all"))
    parser.add_argument("--task", nargs="+", help="Exact native IDs as strings")
    parser.add_argument("--lab", type=Path, default=Path(".."), help=SUPPRESS)
    parser.add_argument("--diagnostic-root-pid", action="store_true",
                        help="Local fixed responses only: sample the root PID instead of delegated groups")
    parser.add_argument("--live", action="store_true", help="Explicitly permit billing through the selected host gateway")
    parser.add_argument("--timeout", type=float, help="Task execution only, seconds (default and maximum 900)")
    parser.add_argument("--budget", type=float, help=SUPPRESS)
    parser.add_argument("--profile", choices=("light", "standard"), default="standard", help=SUPPRESS)
    parser.add_argument("--output", type=Path, help="Remote batch label (default: config filename without extension)")
    parser.add_argument("--resume", action="store_true", help="Require an existing matching batch")
    parser.add_argument("--limit", type=int, help="Dispatch at most N cases this invocation")
    parser.add_argument("--retry-failed", action="store_true", help="Include failed or invalid attempts in the queue")


def _resume(path, plan):
    from .report import check, read_rows

    if json.loads((path / "plan.json").read_bytes()) != plan:
        raise ConfigError("Resume requires the same matrix, order, profile, lab, scope and limits")
    batch = path / "batch.jsonl"
    if not batch.exists():
        return {}
    # Keep every old index and archive, even if interrupted during a JSONL write.
    history = path / ("batch-" + uuid4().hex + ".jsonl")
    history.write_bytes(batch.read_bytes())
    valid = {r["reference"] for r in check([path])["cases"]}
    rows = {}
    try:
        for item in read_rows(history):
            if item.get("reference") in valid:
                rows[item["case"]] = item
    except ValueError:
        # Only the independently verified prefix can be reused.
        pass
    return rows


def _run_batch(args, path, plan, model, key):
    import fcntl

    with (path / ".batch.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ConfigError("Another runner owns this batch") from exc
        if getattr(args, "resume", False):
            rows = _resume(path, plan)
        else:
            (path / "plan.json").write_bytes(encode(plan))
            rows = {}
        batch = path / "batch.jsonl"

        def publish():
            temporary = path / "batch.jsonl.tmp"
            temporary.write_bytes(b"".join(encode(r) + b"\n" for r in rows.values()))
            temporary.replace(batch)

        publish()
        good = True
        for case, (h, w, n) in plan["cases"].items():
            if case in rows:
                print(case, "verified", flush=True)
                continue
            result = run(args.lab.resolve(), path, case, h, w, n, args, model, key)
            rows[case] = dict(case=case, **{k: v for k, v in result.items()
                              if k not in ("coverage", "harness_resources", "workload_resources")})
            publish()
            print(case, result.get("error", "OK"), flush=True)
            good &= result["ok"]
        return 0 if good else 1


def main(args, argv=None):
    if getattr(args, "config", None):
        from ..remote.client import run as remote_run
        return remote_run(args, argv)
    if getattr(args, "limit", None) is not None or getattr(args, "retry_failed", False):
        raise ConfigError("Batch options require --config")
    sandbox.preflight()
    args.task = args.task or [1]
    for limit in (args.timeout, args.budget):
        if limit is not None and (not math.isfinite(limit) or limit <= 0):
            raise ConfigError("Limits must be positive and finite")
    if args.budget and not args.live:
        raise ConfigError("--budget requires --live")
    resume = getattr(args, "resume", False)
    if resume and (not args.output or args.live):
        raise ConfigError("--resume requires --output and is only available for fixed SSE runs")
    for axis in (args.harness, args.workload, args.task):
        if len(set(axis)) != len(axis) or ("all" in axis and len(axis) > 1):
            raise ConfigError("Select each value once, or use all alone")
    if not args.diagnostic_root_pid and not os.environ.get("ART_CGROUP_PARENT") and argv is not None:
        return delegate(argv)
    parent = parent_for(args.diagnostic_root_pid, args.live)
    model, key = load_model(Path(".env")) if args.live else (None, None)
    path = args.output or args.data_root / "edge" / uuid4().hex
    if not resume:
        path.mkdir(mode=0o700, parents=True)
    print(path, flush=True)
    harnesses = HARNESSES if "all" in args.harness else args.harness
    workloads = WORKLOADS if "all" in args.workload else args.workload
    cases = {f"{i:03d}-{h}-{w}-{n}": [h, w, n]
             for i, (h, w, n) in enumerate(product(harnesses, workloads, args.task), 1)}
    plan = dict(layout_version=VERSION, harness_filesystem=sandbox.POLICY, cases=cases, profile=args.profile, lab=str(args.lab.resolve()), timeout=args.timeout,
                mode="live" if args.live else "fixed_sse", model=model.name if model else "gpt-4o",
                scope="cgroup_v2" if parent else "root_pid")
    return _run_batch(args, path, plan, model, key)
