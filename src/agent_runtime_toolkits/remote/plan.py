"""Public plan and role-specific settings. Never open the provider file on A."""

import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import psutil

from ..config import ConfigError
from ..edge.gateway import encode
from ..edge.model import _dotenv, load_model
from ..edge.runner import HARNESSES, WORKLOADS


def digest(data):
    return hashlib.sha256(data).hexdigest()


def selected(values, available):
    if values in ("all", ["all"]):
        return list(available)
    if (
        not isinstance(values, list)
        or not values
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
    if (
        trace["retry_owner"] != "sdk"
        or trace["max_extra_attempts"] != 3
        or trace["route"] not in ("gateway", "direct_fixture")
        or coll["edge_profile"] not in ("off", "core", "full")
        or coll["native_events"] not in ("milestones", "default", "detailed")
        or coll["overhead_limit_pct"] != 5
        or any(
            type(coll[k]) is not int or not 1 <= coll[k] <= 60000
            for k in ("harness_interval_ms", "detail_interval_ms", "server_interval_ms")
        )
    ):
        raise ConfigError("Unsupported collection or tracing configuration")
    calibration = (
        coll["edge_profile"] != "full"
        or coll["native_events"] != "milestones"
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
    cfg["base"] = {
        "layout_version": 6,
        "protocol_version": 1,
        "sampler": "native_c",
        "network_scope": "application_and_host",
        "trajectory": "redacted",
        "shader_cache": bool(cfg["deployment"]["server"].get("shader_cache")),
        "deployment": exp["deployment"],
        "profile": name,
        "mode": model["mode"],
        "collection": coll,
        "model_trace": trace,
        "calibration": calibration,
        "routes": {w: cfg["workloads"][w]["base_url"] for w in ws}
        | {"model": model["gateway_url"], "control": exp["control_url"]},
        "harnesses": hs,
        "workloads": ws,
        "tasks": {w: selected(cfg["workloads"][w]["tasks"], (1, 2, 3)) for w in ws},
    }
    key = Path(exp["control_key_file"]).read_text().strip()
    if not re.fullmatch("[a-zA-Z0-9_-]{32,128}", key):
        raise ConfigError("Require an independent random control key")
    cfg["control_key"] = key
    return cfg


def plan(base, body):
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
    cases = {}
    for h in hs:
        for w in ws:
            for n in selected(body.get("task") or "all", base["tasks"][w]):
                cases[f"{len(cases) + 1:03}-{h}-{w}-{n}"] = [h, w, n]
    return dict(
        base,
        cases=cases,
        count=len(cases),
        **({"idle_seconds": idle} if idle else {}),
        timeout_s=body.get("timeout_s"),
        selection={"harness": hs, "workload": ws, "task": body.get("task")},
    )


def provider(cfg, file):
    if cfg["base"]["mode"] == "fixed_sse":
        return None, None
    model = cfg["models"][cfg["base"]["profile"]]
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
            raise ConfigError(f"Remote {method} HTTP {response.status}: {data[:128]!r}")
        return json.loads(data)
    finally:
        conn.close()
