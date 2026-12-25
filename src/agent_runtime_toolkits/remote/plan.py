"""Public plan and role-specific settings. Never open the provider file on A."""

import http.client
import ipaddress
import json
import os
import random
import re
import socket
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import psutil

from ..config import ConfigError
from ..edge.gateway import encode
from ..edge.model import MAX_RETRIES, _dotenv, load_model
from ..edge.native import CLAW_TOOL_ITERATIONS, dsh_settings
from ..edge.runner import HARNESSES, WORKLOADS
from ..edge.sandbox import POLICY
from ..workloads.alfworld import ENVIRONMENT_STEPS, EVAL_CONFIG
from .comparison import IDLE_TIMEOUT_SECONDS, read_comparison


# PUT waits for the worker, the internal result RPC, cleanup and durable publication.
EXECUTION_SECONDS = 900
STARTUP_SECONDS = 180
FINALIZE_SECONDS = 600
RESULT_GRACE_SECONDS = 30
CLEANUP_SECONDS = 30
UPLOAD_GRACE_SECONDS = RESULT_GRACE_SECONDS + CLEANUP_SECONDS + 60
MAX_BODY_BYTES = 64 * 1024**2
CONTROL_BUSY = {"error": "Server busy processing another control request"}


class ControlBusy(ConfigError):
    """The server rejected the request before dispatching it."""


def execution_seconds(value):
    if value is None:
        return EXECUTION_SECONDS
    if type(value) not in (int, float) or not 0 < value <= EXECUTION_SECONDS:
        raise ConfigError("--timeout must be positive and at most 900 seconds")
    return value


def selected(values, available):
    if values in ("all", ["all"]):
        return list(available)
    if (
        not isinstance(values, list)
        or not values
        or not available
        or any(type(x) is not type(next(iter(available))) or x not in available for x in values)
        or len(set(values)) != len(values)
    ):
        raise ConfigError(f"Expected unique selections from {list(available)}")
    return values


def validate_url(url, experiment, edge):
    parsed = urlsplit(url)
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.scheme not in (("https", "http") if experiment.get("allow_http") else ("https",))
        or parsed.query
        or parsed.fragment
        or parsed.port == 0
        or re.search(r'[\s"\\]', url)
    ):
        raise ConfigError("Invalid service URL or HTTP not explicitly enabled")
    if experiment["deployment"] != "local_http":
        local = {x.address for entries in psutil.net_if_addrs().values() for x in entries} if edge else set()
        for entry in socket.getaddrinfo(parsed.hostname, None):
            addr = ipaddress.ip_address(entry[4][0])
            addr = getattr(addr, "ipv4_mapped", None) or addr
            if addr.is_loopback or addr.is_unspecified or str(addr) in local:
                raise ConfigError("Remote URL resolves to loopback, wildcard or edge node")


def settings(args, *, server=False):
    cfg = tomllib.loads(args.config.read_text())
    exp = cfg["experiment"]
    if exp["deployment"] not in ("vm_host", "local_http", "physical_remote") or exp.get("order") != "serial":
        raise ConfigError("Invalid deployment or order")
    name = args.model or exp["model"]
    if name not in cfg["models"]:
        raise ConfigError("Unknown model profile")
    model = cfg["models"][name]
    if model["mode"] != ("live" if args.live else "fixed_sse"):
        raise ConfigError("Both endpoints must explicitly select live profile and --live")
    if not model["gateway_url"].endswith("/v1"):
        raise ConfigError("Gateway URL must end in /v1")
    trace = cfg["model_trace"]
    coll = cfg["collection"]
    if "native_events" in coll:
        raise ConfigError("Remove collection.native_events on both endpoints. Use Gateway capture.")
    if (
        trace["retry_owner"] not in ("gateway", "sdk")
        or trace["max_extra_attempts"] not in (MAX_RETRIES, 3)
        or trace["route"] not in ("gateway", "direct_fixture")
        or coll["edge_profile"] not in ("off", "core", "full")
        or coll["overhead_limit_pct"] != 5
        or any(
            type(coll[k]) is not int or not 1 <= coll[k] <= 60000
            for k in ("harness_interval_ms", "detail_interval_ms", "server_interval_ms")
        )
    ):
        raise ConfigError("Unsupported collection or tracing configuration")
    calibration = (
        coll["edge_profile"] != "full"
        or not trace["gateway_capture"]
        or trace["route"] != "gateway"
    )
    if calibration and (args.live or not cfg.get("calibration", {}).get("fixture_only")):
        raise ConfigError("Controls require explicit fixture-only calibration")
    hs = selected(exp["harnesses"], HARNESSES)
    ws = selected(exp["workloads"], WORKLOADS)
    for url in [
        exp["control_url"],
        model["gateway_url"],
        *([] if args.live else [model["fixture_url"]]),
        *(cfg["workloads"][w]["base_url"] for w in ws),
    ]:
        validate_url(url, exp, not server)
    if exp.get("mode") != "benchmark" or any(cfg["workloads"][w].get("evaluation") != "native" for w in ws):
        raise ConfigError("Require experiment.mode=benchmark and evaluation=native")
    if (
        type(exp.get("trials", 1)) is not int
        or exp.get("trials", 1) < 1
        or type(exp.get("seed", 42)) is not int
    ):
        raise ConfigError("Require positive trials and an integer seed")
    cfg["base"] = {
        "experiment_mode": "benchmark",
        "trials": exp.get("trials", 1),
        "seed": exp.get("seed", 42),
        "vision": model.get("vision") is True,
        "task_sets": {w: cfg["workloads"][w].get("task_set") for w in ws},
        "layout_version": 7,
        "protocol_version": 2,
        "sampler": "native_c",
        "local_tools": "native",
        "harness_filesystem": POLICY,
        "network_scope": "application_and_host",
        "trajectory": "redacted",
        "shader_cache": bool(cfg["deployment"]["server"].get("shader_cache")),
        "deployment": exp["deployment"],
        "profile": name,
        "mode": model["mode"],
        "collection": coll,
        "model_trace": dict(trace, retry_owner="gateway", max_extra_attempts=MAX_RETRIES, proxy=False),
        "calibration": calibration,
        "routes": {w: cfg["workloads"][w]["base_url"] for w in ws}
        | {"model": model["gateway_url"], "control": exp["control_url"]},
        "harnesses": hs,
        "workloads": ws,
        "tasks": {w: cfg["workloads"][w]["tasks"] for w in ws},
    }
    if "simuhome" in ws:
        docs = cfg["workloads"]["simuhome"].get("cluster_doc", False)
        if type(docs) is not bool:
            raise ConfigError("Require boolean simuhome.cluster_doc")
        if docs and args.live:
            cfg["base"]["simuhome_cluster_doc"] = True
    if "alfworld-visual" in ws:
        visual = cfg["workloads"]["alfworld-visual"]
        if "use_gt_relations" in visual or "carrying_horizon" in visual:
            raise ConfigError("Remove use_gt_relations and carrying_horizon for the upstream ALFWorld evaluation")
        cfg["base"]["alfworld_observation"] = dict(
            frames=1, history="native_text", environment_steps=ENVIRONMENT_STEPS,
            config=EVAL_CONFIG, controller="oracle", load_receps=False,
        )
    if "comparison_file" in exp:
        comparison = read_comparison(exp["comparison_file"])
        if any(key in comparison or key == "zeroclaw_context_window" for key in model):
            raise ConfigError("Set controlled generation parameters only in experiment.comparison_file")
        for key, target in (("context_capacity", "context_window"), ("output_capacity", "max_output_tokens")):
            if key in model and (type(model[key]) is not int or model[key] < comparison[target]):
                raise ConfigError(f"Model {key} below the controlled budget")
        if calibration or trace["retry_owner"] != "gateway" or trace["max_extra_attempts"] != MAX_RETRIES:
            raise ConfigError("Controlled benchmarks require Gateway capture and the shared retry policy")
        cfg["base"]["comparison"] = comparison
    elif "zeroclaw_context_window" in model:
        window = model["zeroclaw_context_window"]
        if type(window) is not int or window < 1:
            raise ConfigError("Require positive integer zeroclaw_context_window")
        cfg["base"]["zeroclaw_context_window"] = window
    key = Path(exp["control_key_file"]).read_text().strip()
    if not re.fullmatch("[a-zA-Z0-9_-]{32,128}", key):
        raise ConfigError("Require an independent random control key")
    cfg["control_key"] = key
    return cfg


def plan(base, body, *, model_protocol="openai"):
    if any(body.get(k) == [] for k in ("harness", "workload", "task")):
        raise ConfigError("Empty selection")
    hs = selected(body.get("harness") or "all", base["harnesses"])
    ws = selected(body.get("workload") or "all", base["workloads"])
    idle = body.get("idle_seconds", 0)
    if idle and (
        not base.get("control_group")
        or type(idle) is not int
        or idle < 1
        or any(h not in ("zeroclaw", "picoclaw") for h in hs)
    ):
        raise ConfigError("Idle probes require S/G controls and a supported REPL or gateway")
    lifecycle = body.get("lifecycle") or "isolated"
    if lifecycle not in ("resident", "isolated") or (base["calibration"] and lifecycle != "isolated"):
        raise ConfigError("Calibration controls require --lifecycle isolated")
    order, coverage, chosen = [], {}, {}
    blocked = 0
    for w in ws:
        ids = selected(base["tasks"][w], base["catalogs"][w]["ids"])
        chosen[w] = selected(body.get("task") or "all", ids)
    for h in hs:
        coverage[h] = {}
        for w in ws:
            catalog = base["catalogs"][w]
            reasons = list(catalog["blocked"])
            if "image" in catalog["requires"] and not base["vision"]:
                reasons.append("model lacks vision")
            stats = coverage[h][w] = dict(
                candidates=len(catalog["ids"]) if catalog.get("full_catalog", True) else None,
                selected=len(chosen[w]),
                missing={},
                unsupported={},
                executable=[],
                scorable=[],
                judge=[],
                completed=0,
            )
            for task in chosen[w]:
                scene = base["scenes"][w + "/" + task]
                if scene["missing"]:
                    stats["missing"][task] = scene["missing"]
                elif reasons or scene.get("unsupported"):
                    stats["unsupported"][task] = reasons + scene.get("unsupported", [])
                else:
                    stats["executable"].append(task)
                    stats["scorable"].append(task)
                    if scene["judge"]:
                        stats["judge"].append(task)
                for trial in range(1, base["trials"] + 1):
                    if lifecycle == "isolated":
                        order.append((h, w, task, trial))
                    if scene["missing"] or reasons or scene.get("unsupported"):
                        blocked += 1
    if lifecycle == "resident":
        # Shuffle each workload once. Each harness sees identical (task, trial) pairs.
        sequence = {}
        for w in ws:
            pairs = [(task, i) for task in chosen[w] for i in range(1, base["trials"] + 1)]
            random.Random(base["seed"]).shuffle(pairs)
            sequence[w] = pairs
        order = [(h, w, t, i) for w in ws for h in hs for t, i in sequence[w]]
    else:
        random.Random(base["seed"]).shuffle(order)
    cases, trials = {}, {}
    for i, (h, w, task, trial) in enumerate(order, 1):
        case = f"{i:06}-{h}-{w}-{trial}"
        cases[case] = [h, w, task]
        trials[case] = {"trial": trial, "seed": base["seed"]}
    frozen = dict(
        base,
        lifecycle=lifecycle,
        cases=cases,
        max_tool_iterations={h: CLAW_TOOL_ITERATIONS for h in hs if h in ("zeroclaw", "picoclaw")},
        mcp_clients={h: "adapter" if h == "pi" else "native" for h in hs},
        count=len(cases),
        trials_by_case=trials,
        coverage=coverage,
        blocked=blocked,
        executable=len(cases) - blocked,
        timeout_s=execution_seconds(body.get("timeout_s")),
        timeout_scope="task_submit_to_task_done",
        startup_timeout_s=STARTUP_SECONDS,
        finalize_timeout_s=FINALIZE_SECONDS,
        selection={"harness": hs, "workload": ws, "task": body.get("task")},
    )
    comparison = base.get("comparison")
    if comparison:
        frozen["max_tool_iterations"] = {h: comparison["max_tool_iterations"] for h in hs}
    if "dsh" in hs:
        frozen["dsh"] = dsh_settings(model_protocol)
        if comparison:
            frozen["dsh"]["reasoning_effort"] = comparison["reasoning_effort"]
    if idle:
        frozen["idle_seconds"] = idle
    return frozen


def preview_summary(plan):
    """Coverage checks are workload-wide. Count trials and merge repeated blockers."""
    summary = {k: plan[k] for k in ("count", "executable", "blocked")}
    if "comparison" in plan:
        summary["comparison"] = plan["comparison"]
    summary["harnesses"] = len(plan["selection"]["harness"])
    summary["workloads"] = {}
    for name in plan["selection"]["workload"]:
        total = ready = 0
        tasks_in_scope = {task for _, w, task in plan["cases"].values() if w == name}
        warnings = {}
        if name == "simuhome" and not plan.get("simuhome_cluster_doc"):
            warnings["SimuHome get_cluster_doc disabled (no embeddings access)"] = sorted(tasks_in_scope)
        judge_tasks = 0
        for task in sorted(tasks_in_scope):
            scene = plan["scenes"][name + "/" + task]
            judge_tasks += int(scene["judge"])
            for message in scene.get("warnings", []):
                warnings.setdefault(message, []).append(task)
        reasons = {}
        for workloads in plan["coverage"].values():
            stats = workloads[name]
            total += stats["selected"] * plan["trials"]
            ready += len(stats["executable"]) * plan["trials"]
            for kind in ("missing", "unsupported"):
                for task, issues in stats[kind].items():
                    for issue in issues:
                        reasons.setdefault(f"{kind}: {issue}", set()).add(task)
        details = []
        for reason, tasks in list(reasons.items())[:5]:
            sample = sorted(tasks)[0]
            suffix = f" (+{len(tasks) - 1} tasks)" if len(tasks) > 1 else ""
            details.append(f"{reason} [{sample}]{suffix}")
        if len(reasons) > 5:
            details.append(f"{len(reasons) - 5} more reasons")
        summary["workloads"][name] = dict(
            total=total, ready=ready, blocked=total - ready, llm_judge_tasks=judge_tasks, reasons=details,
            warnings=warnings,
        )
    return summary


def verify_plan(doc):
    if doc["layout_version"] != 7 or not re.fullmatch("[0-9a-f]{32}", doc["batch_id"]):
        raise ConfigError("Expected native layout v7")


def provider(cfg, file):
    if cfg["base"]["mode"] == "fixed_sse":
        return None, None
    return resolve_provider(cfg["models"][cfg["base"]["profile"]], file)


PROJECT_ROOT = Path(__file__).resolve().parents[3]


def resolve_provider(model, file):
    if file is None:
        # Only auto-load from a source checkout, never an installed package's lib directory.
        default = PROJECT_ROOT / ".env"
        if (PROJECT_ROOT / "pyproject.toml").is_file() and default.exists():
            file = default
    values = (_dotenv(file) if file else {}) | os.environ
    for dest, source in [
        ("MODEL_NAME", "name"),
        ("MODEL_PROTOCOL", "protocol"),
        ("MODEL_BASE_URL", "base_url"),
        ("MODEL_API_KEY_ENV", "key_selector"),
    ]:
        values[dest] = values.get(model.get(source + "_env", dest), "")
    parsed, key = load_model(file, variables=values)
    if not parsed.base_url.startswith("https://"):
        raise ConfigError("Provider requires HTTPS")
    return parsed, key


def model_env(model, key):
    """Credentials go only to the worker, never into its recorded inputs."""
    env = dict(OPENAI_API_KEY=key, OPENAI_API_BASE=model.base_url, OPENAI_BASE_URL=model.base_url)
    return env


def node():
    return {
        "host": socket.gethostname(),
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "kernel": os.uname().release,
        "cpus": os.cpu_count(),
        "memory_bytes": psutil.virtual_memory().total,
        "utc_ns": time.time_ns(),
        "mono_ns": time.monotonic_ns(),
        "sync_error_ns": None,
    }


def request(url, method="GET", payload=None, key=None, headers=None, timeout=180):
    parsed = urlsplit(url)
    cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = cls(parsed.hostname, parsed.port, timeout=timeout)
    fields = {"Content-Type": "application/json", **(headers or {})}
    if key:
        fields["Authorization"] = "Bearer " + key
    try:
        conn.request(method, parsed.path, payload if isinstance(payload, bytes) else encode(payload), fields)
        response = conn.getresponse()
        data = response.read()
        if response.status != 200:
            busy = response.status == 409 and data == encode(CONTROL_BUSY)
            error = ControlBusy if busy or response.status in (408, 429, 500, 502, 503, 504) else ConfigError
            raise error(f"Remote {method} HTTP {response.status}: {data[:128]!r}")
        return json.loads(data)
    finally:
        conn.close()
