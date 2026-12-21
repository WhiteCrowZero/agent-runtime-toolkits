"""Edge preparation and spooling. No Python supervisor remains during the measured window."""

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ..collectors.scope import ResourceScope, counters
from ..config import ConfigError
from ..edge.delegation import delegate, parent_for
from ..edge.gateway import encode
from ..edge.runner import HERE, environment, harness
from .calibration import configure
from .plan import digest, node, request, settings, validate_url


def script(path, cwd, env, command, stdin="/dev/null"):
    args = ["env", "-i", *(k + "=" + v for k, v in env.items()), *map(str, command)]
    path.write_text(
        f"cd {shlex.quote(str(cwd))} || exit 125\nexec {shlex.join(args)}"
        f" <{shlex.quote(str(stdin))} >{shlex.quote(str(path.with_suffix('.log')))} 2>&1\n"
    )


def launch(state, item):
    folder = Path(state["folder"])
    home = folder / "home"
    home.mkdir(mode=0o700)
    name, cfg = item["harness"], item["cfg"]
    sdk = Path(state["root"]) / name
    env = environment(home)
    cmd = harness(name, sdk, home, cfg, env)
    stdin = "/dev/null"
    if name == "zeroclaw":
        stdin = home / "input"
        stdin.write_text(cfg["prompt"] + "\n/exit\n")
    if state.get("idle_seconds"):
        os.mkfifo(home / "gate", 0o600)
        if name == "zeroclaw":
            stdin = home / "gate"
    if name == "picoclaw":
        script(folder / "driver.sh", home, env, ["node", HERE / "pico.mjs"])
    script(folder / "agent.sh", home if name in ("zeroclaw", "dsh") else sdk, env, cmd, stdin)
    state["node"] = node()
    state["harness"] = name
    artifact = Path(cmd[0]) if Path(cmd[0]).is_absolute() else Path(shutil.which(cmd[0]))
    stat = artifact.stat()
    cache_key = f"{artifact}-{stat.st_size}-{stat.st_mtime_ns}"
    cache = state.setdefault("artifacts", {})
    if cache_key not in cache:
        with artifact.open("rb") as binary:
            cache[cache_key] = hashlib.file_digest(binary, "sha256").hexdigest()
    state["runtime"] = {"path": str(artifact), "sha256": cache[cache_key]}
    revision = subprocess.run(
        ["git", "-C", sdk, "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    state["runtime"]["revision"] = revision.stdout.strip() or None
    entry = {
        "dsh": "apps/cli/lib/bin.js",
        "pi": "packages/coding-agent/src/index.ts",
        "oh-my-pi": "packages/coding-agent/src/index.ts",
        "openhands": "openhands-sdk/openhands/sdk/llm/llm.py",
    }.get(name)
    if entry and (sdk / entry).is_file():
        state["runtime"].update(entry=entry, entry_sha256=digest((sdk / entry).read_bytes()))
    state["runtime"]["bridge_sha256"] = digest(
        (
            HERE
            / {
                "dsh": "dsh.mjs",
                "pi": "bridge.mjs",
                "oh-my-pi": "bridge.mjs",
                "openhands": "bridge.py",
                "zeroclaw": "native.py",
                "picoclaw": "pico.mjs",
            }[name]
        ).read_bytes()
    )
    coll = state["collection"]
    parent = state["parent"]
    scope = ResourceScope({"parent": parent} if parent else None)
    scope.wrap(cmd)
    state["scope"] = scope.report
    if parent:
        observer = Path(parent) / ("art-observer-" + state["id"])
        observer.mkdir()
        state["observer"] = str(observer)
        state["original"] = "/sys/fs/cgroup" + Path("/proc/self/cgroup").read_text().strip().split("::")[1]
        state["observer_start"] = counters(Path(state["observer"]))
    (folder / "state.json").write_bytes(encode({k: v for k, v in state.items() if k != "key"}))
    fast = coll["harness_interval_ms"] if coll["edge_profile"] != "off" else 0
    slow = coll["detail_interval_ms"] if coll["edge_profile"] == "full" else 0
    if state.get("idle_seconds"):
        subprocess.Popen([sys.executable, "-m", __package__ + ".idle", str(folder)])
    os.chdir(folder)
    os.execv(
        state["meter"],
        [
            state["meter"],
            str(scope.folder or "-"),
            str(fast),
            str(slow),
            str(int(name == "picoclaw")),
            str(state["timeout"] or 0),
            state.get("observer", "-"),
            state.get("original", "-"),
            sys.executable,
            "-m",
            __package__ + ".client",
        ],
    )


def collect(state):
    folder = Path(state["folder"])
    scope = state["scope"]
    meter = json.loads((folder / "meter.json").read_bytes())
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
        "events": [],
        "default_events": [],
        "clock_end": node(),
        "control": state["control"],
    }
    if (folder / "idle.json").exists():
        evidence["idle"] = json.loads((folder / "idle.json").read_bytes())
    for name in ("fast.bin", "detail.raw"):
        if (folder / name).is_file():
            evidence[name] = base64.b64encode((folder / name).read_bytes()).decode()
    home = folder / "home"
    for file in [
        home / "milestones.json",
        home / "session.jsonl",
        *home.glob(".zeroclaw/**/runtime-trace.jsonl"),
        *home.glob(".picoclaw/**/sessions/*.jsonl"),
        *home.glob("workspace/**/sessions/*.jsonl"),
        *home.glob(".dsh/**/sessions/**/*.jsonl"),
    ]:
        if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(home):
            continue
        if file.name == "milestones.json":
            evidence["events"] = json.loads(file.read_bytes())
        else:
            for line in file.read_bytes().splitlines()[:4096]:
                try:
                    entry = json.loads(line)
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("message") in ("llm_request", "llm_response", "tool_call", "tool_result"):
                        entry["type"] = entry["message"]
                    if file.name == "runtime-trace.jsonl":
                        if "type" not in entry:
                            continue
                        for k in (
                            "turn_id",
                            "iteration",
                            "duration_ms",
                            "prompt_tokens",
                            "completion_tokens",
                        ):
                            if k in entry.get("attributes", {}):
                                entry[k] = entry["attributes"][k]
                    evidence["default_events"].append(
                        {
                            k: entry[k]
                            for k in (
                                "type",
                                "timestamp",
                                "role",
                                "id",
                                "seq",
                                "ts",
                                "trace_id",
                                "@timestamp",
                                "turn_id",
                                "iteration",
                                "duration_ms",
                                "prompt_tokens",
                                "completion_tokens",
                            )
                            if k in entry
                        }
                    )
                except ValueError:
                    continue
    log = (folder / "agent.log").read_text(errors="replace")
    if state["harness"] in ("zeroclaw", "picoclaw"):
        evidence["log_markers"] = re.findall(
            r"\b(?:llm_request|llm_response|tool_call|tool_result|agent\.llm\.\w+)\b", log
        )
    if meter["exit_code"] or meter["driver_status"]:
        evidence["error_tail"] = re.sub(
            r"(?:https?://|token[=:])\S+|[a-f0-9]{40,}", "[redacted]", log[-1200:]
        )
    return evidence


def upload(state, evidence):
    folder = Path(state["folder"])
    payload = encode(evidence)
    (folder / "pending.json").write_bytes(payload)
    for attempt in range(3):
        try:
            result = request(
                state["url"] + "/v1/runs/" + state["id"] + "/evidence",
                "PUT",
                payload,
                state["key"],
                {"X-Content-SHA256": digest(payload)},
            )
            if result["run_id"] != state["id"]:
                raise ConfigError("Invalid server acknowledgment")
            print(result["case"], result["status"], flush=True)
            shutil.rmtree(folder)
            return
        except OSError:
            if attempt == 2:
                raise
            time.sleep(1)


def advance(state):
    while True:
        begin = time.monotonic_ns()
        item = request(state["url"] + "/v1/batches/" + state["batch"] + "/next", "POST", {}, state["key"])
        state["control"] = {
            "start_ns": begin,
            "end_ns": time.monotonic_ns(),
            "operation": "next",
            "request_bytes": 2,
            "response_bytes": len(encode(item)),
        }
        if item.get("complete"):
            if item["paused"]:
                print("Provider configuration error, remaining cases paused", flush=True)
            return int(not item["ok"])
        if "failed" in item:
            print(item["failed"]["case"], item["failed"]["status"], flush=True)
            continue
        folder = Path(tempfile.mkdtemp(dir=state["spool"]))
        state.update(id=item["run_id"], folder=str(folder))
        try:
            for route in ("url", "tool_url"):
                validate_url(item["cfg"][route], state["experiment"], True)
            launch(state, item)
        except (OSError, ValueError, ConfigError, KeyError, TypeError, RuntimeError) as exc:
            os.chdir(state["cwd"])
            upload(state, {"run_id": state["id"], "error": "launch:" + type(exc).__name__})


def batch_label(output, resume):
    if output:
        return str(output)
    if resume:
        raise ConfigError("--resume requires --output LABEL")
    return time.strftime("%Y%m%d-%H%M%S")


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
    if args.resume and args.live:
        raise ConfigError("Cannot resume live requests")
    if args.diagnostic_root_pid and (args.live or exp["deployment"] != "local_http"):
        raise ConfigError("Root PID diagnostics are local fixed-only")
    if (
        args.budget
        or args.profile != "standard"
        or (args.timeout is not None and not 0 < args.timeout < float("inf"))
    ):
        raise ConfigError("Use TOML collection settings, positive timeout and no v5 budget")
    resolved = configure(cfg["base"], args.control)
    url = exp["control_url"]
    body = {
        "base": cfg["base"],
        "preview": args.plan_only,
        "control_group": args.control,
        "idle_seconds": args.idle_seconds,
        "harness": args.harness,
        "workload": args.workload,
        "task": args.task,
        "timeout_s": args.timeout,
        "label": str(args.output or ""),
        "resume": args.resume,
    }
    if args.plan_only:
        preview = request(url + "/v1/batches", "POST", body, cfg["control_key"])
        print(json.dumps(preview, indent=2))
        return 0
    body["label"] = batch_label(args.output, args.resume)
    if not args.diagnostic_root_pid and not os.getenv("ART_CGROUP_PARENT"):
        return delegate(argv)
    parent = parent_for(args.diagnostic_root_pid, args.live)
    deployment = cfg["deployment"]["edge"]
    spool = Path(deployment["spool"]).resolve()
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    source = Path(__file__).with_name("meter.c")
    meter = spool / ("meter-" + digest(source.read_bytes())[:16])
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
        if response["role"] != role or response["version"] != 6 or response["mode"] != cfg["base"]["mode"]:
            raise ConfigError("Remote capability mismatch")
    print("Output label:", body["label"], flush=True)
    start = request(url + "/v1/batches", "POST", body, cfg["control_key"])
    return advance(
        {
            "batch": start["batch_id"],
            "url": url,
            "key": cfg["control_key"],
            "experiment": exp,
            "collection": resolved["collection"],
            "root": str(Path(deployment["harness_root"]).resolve()),
            "cwd": os.getcwd(),
            "parent": parent,
            "meter": str(meter),
            "spool": str(spool),
            "timeout": args.timeout,
            "idle_seconds": args.idle_seconds,
        }
    )


if __name__ == "__main__":
    state = json.loads(Path("state.json").read_bytes())
    os.chdir(state["cwd"])
    state["key"] = Path(state["experiment"]["control_key_file"]).read_text().strip()
    try:
        evidence = collect(state)
    except (OSError, ValueError, ConfigError, KeyError, TypeError, RuntimeError) as exc:
        evidence = {"run_id": state["id"], "error": "collection:" + type(exc).__name__}
    upload(state, evidence)
    sys.exit(advance(state))
