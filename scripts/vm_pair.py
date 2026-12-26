"""Prepare or check two independent vm_host TOMLs. No work dispatch or key generation."""

import argparse
import json
from pathlib import Path
import re
import tomllib
from urllib.parse import urlsplit


def deployment(cfg, shift=0):
    """Validate the default Windows +1000 relay and optionally relocate B2 in place."""
    exp = cfg["experiment"]
    server = cfg["deployment"]["server"]
    if exp["deployment"] != "vm_host" or server["bind_address"] != "127.0.0.1":
        raise ValueError("Expected vm_host with WSL loopback")
    host = urlsplit(exp["control_url"]).hostname
    ports = {}

    def move(section, key, role):
        port = section[key]
        if type(port) is not int or not 1024 <= port + shift <= 64535:
            raise ValueError(f"Invalid port for {role}")
        ports[role] = section[key] = port + shift

    def route(section, key, role, suffix=""):
        if section[key] != f"http://{host}:{ports[role] - shift + 1000}{suffix}":
            raise ValueError(f"{role}: expected {host} and WSL port + 1000 in {key}")
        section[key] = f"http://{host}:{ports[role] + 1000}{suffix}"

    for role in ("control", "model", "fixture"):
        move(server, role + "_port", role)
    for role in server["ports"]:
        move(server["ports"], role, role)
    route(exp, "control_url", "control")
    for model in cfg["models"].values():
        route(model, "gateway_url", "model", "/v1")
        if model["mode"] == "fixed_sse":
            route(model, "fixture_url", "fixture", "/v1")
    for role, workload in cfg["workloads"].items():
        route(workload, "base_url", role)
    if shift:
        exp["control_key_file"] = ".runtime/remote-vm2.key"
        for section, key in ((server, "output_root"), (server, "shader_cache"), (cfg["deployment"]["edge"], "spool")):
            if section.get(key):
                section[key] = str(Path(section[key])) + "-vm2"
    return host, ports


def render(text, cfg):
    # Preserve comments and native task arrays in the repository's section-based TOMLs.
    section = cfg
    result = []
    for line in text.splitlines():
        if header := re.fullmatch(r"\[([\w.-]+)]\s*(?:#.*)?", line):
            section = cfg
            for part in header[1].split("."):
                section = section[part]
        elif entry := re.fullmatch(r'(\s*([\w-]+)\s*=\s*)("[^"]*"|[0-9]+)(\s*(?:#.*)?)', line):
            value = section[entry[2]]
            if value != tomllib.loads("x=" + entry[3])["x"]:
                line = entry[1] + json.dumps(value, ensure_ascii=False) + entry[4]
        result.append(line)
    output = "\n".join(result) + "\n"
    if tomllib.loads(output) != cfg:
        raise ValueError("Unsupported TOML formatting, no output written")
    return output


def check(configs):
    used = set()
    for i, cfg in enumerate(configs, 1):
        host, ports = deployment(cfg)
        for role, port in ports.items():
            for p in (port, port + 1000):
                if p in used:
                    raise ValueError(f"Port collision at {p} ({role})")
                used.add(p)
        print(f"B{i} 127.0.0.1 -> {host}:", " ".join(f"{r}={p}/{p+1000}" for r, p in ports.items()))
    left, right = [Path(c["experiment"]["control_key_file"]).resolve() for c in configs]
    if left == right or (left.is_file() and right.is_file() and left.read_bytes().strip() == right.read_bytes().strip()):
        raise ValueError("Use separate control keys")
    for key in (left, right):
        if not key.is_file():
            print(f"Key not provisioned: {key}")
    locations = []
    for cfg in configs:
        server = cfg["deployment"]["server"]
        for key in ("output_root", "shader_cache"):
            if server.get(key):
                path = Path(server[key]).resolve()
                if any(path.is_relative_to(p) or p.is_relative_to(path) for p in locations):
                    raise ValueError(f"Overlapping server directories: {path}")
                locations.append(path)
        print("Archive root:", server["output_root"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    parser.add_argument("--write-second", type=Path, help="Create a new B2 copy with ports +2000 and independent paths")
    args = parser.parse_args()
    try:
        first, second = [p.read_text(encoding="utf-8") for p in (args.first, args.second)]
        a, b = tomllib.loads(first), tomllib.loads(second)
        if args.write_second:
            deployment(b, 2000)
            second = render(second, b)
        check((a, b))
        if args.write_second:
            with args.write_second.open("x", encoding="utf-8") as dest:
                dest.write(second)
            print("A2/B2/relay 2 config:", args.write_second)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
