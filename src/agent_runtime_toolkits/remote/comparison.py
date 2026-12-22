"""One public budget for native launchers, Gateway and archive review."""

import os
import shutil
import subprocess
import tomllib
from pathlib import Path

from ..config import ConfigError
from ..workloads.alfworld import ENVIRONMENT_STEPS

IDLE_TIMEOUT_SECONDS = 600
COMPARISON_FAILURES = ("iteration_limit", "decision_limit", "visual_mismatch",
                       "context_budget_exceeded", "output_budget_exceeded")


def read_comparison(path):
    try:
        data = tomllib.loads(Path(path).read_text())
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError("Cannot read experiment.comparison_file") from exc
    counts = {"context_window", "max_output_tokens", "max_tool_iterations", "alfworld_max_decisions",
              "alfworld_frames", "idle_timeout_s"}
    fields = counts | {"temperature", "top_p", "reasoning_effort"}
    if set(data) != fields:
        raise ConfigError(f"Missing or unknown comparison fields: {sorted(set(data) ^ fields)}")
    if any(type(data[k]) is not int or data[k] < 1 for k in counts):
        raise ConfigError("Comparison budgets must be positive integers")
    if data["context_window"] != 131072 or data["max_output_tokens"] >= data["context_window"]:
        raise ConfigError("Controlled context must be 131072 with room for input")
    if (type(data["temperature"]) not in (float, int) or not 0 <= data["temperature"] <= 2
            or type(data["top_p"]) not in (float, int) or not 0 < data["top_p"] <= 1):
        raise ConfigError("Require 0 <= temperature <= 2 and 0 < top_p <= 1")
    if data["reasoning_effort"] not in ("low", "medium", "high"):
        raise ConfigError("Unsupported reasoning_effort")
    if data["alfworld_frames"] != 1 or data["idle_timeout_s"] != IDLE_TIMEOUT_SECONDS:
        raise ConfigError("Controlled runs require one current frame and 600 s idle protection")
    if not ENVIRONMENT_STEPS <= data["alfworld_max_decisions"] < data["max_tool_iterations"]:
        raise ConfigError("ALFWorld needs at least 50 decisions and spare tool iterations")
    return data


def resolve_node(names):
    """Honor a compatible PATH first. A delegated or SSH shell may lack NVM initialization."""
    if not any(h in names for h in ("pi", "dsh", "picoclaw")):
        return None
    candidates = []
    if node := shutil.which("node"):
        candidates.append(Path(node))
    nvm = Path(os.environ.get("NVM_DIR") or Path.home() / ".nvm")
    candidates.extend(sorted(nvm.glob("versions/node/v24.*/bin/node"), reverse=True))
    for candidate in candidates:
        try:
            result = subprocess.run([candidate, "-p", "process.versions.node"], capture_output=True,
                                    timeout=5, text=True, check=True)
            version = tuple(map(int, result.stdout.strip().split(".")))
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        if "dsh" in names and not ((24, 22, 3) <= version < (25,) or version >= (26, 13, 1)):
            continue
        if "pi" in names and version < (22, 19, 0):
            continue
        if "picoclaw" in names and version < (22, 4, 0):
            continue
        return str(candidate.absolute())
    raise ConfigError("No compatible Node in PATH or NVM. Use Node 24.22.3+ (24.x)")


def check_installation(root, names):
    """Check only selected entry points, before reserving a batch. Never launch a Harness."""
    files = {
        "pi": ["packages/coding-agent/src/index.ts", "node_modules/tsx/package.json"],
        "oh-my-pi": ["packages/coding-agent/src/index.ts"],
        "dsh": ["apps/cli/lib/bin.js", "packages/sdk/client/lib/index.js"],
    }
    programs = {"openhands": ".venv/bin/python", "zeroclaw": "target/release/zeroclaw",
                "picoclaw": "build/picoclaw-linux-amd64"}
    missing = []
    for name in names:
        source = root / name
        for item in files.get(name, ()):
            if not (source / item).is_file():
                missing.append(str(source / item))
        if name in programs:
            path = source / programs[name]
            if not path.is_file() or not os.access(path, os.X_OK):
                missing.append(str(path))
        if name == "oh-my-pi":
            bun = source / "bin/bun"
            if not (os.access(bun, os.X_OK) if bun.exists() else shutil.which("bun")):
                missing.append("oh-my-pi: bun")
    if missing:
        raise ConfigError("Missing Harness dependencies: " + ", ".join(missing))
    return resolve_node(names)


def generation(plan):
    """Choose exactly one output-limit spelling for the upstream dialect."""
    cfg = plan["comparison"]
    protocol = plan.get("provider_protocol", "openai")
    key = "max_completion_tokens" if protocol == "openai" else "max_tokens"
    params = {key: cfg["max_output_tokens"], "temperature": cfg["temperature"],
              "top_p": cfg["top_p"], "reasoning_effort": cfg["reasoning_effort"]}
    if protocol in ("deepseek", "bigmodel"):
        params["thinking"] = {"type": "enabled"}
    return params


# Remove SDK defaults that would independently change sampling or cache routing.
GENERATION_KEYS = ("max_tokens", "max_completion_tokens", "max_output_tokens", "temperature",
                   "top_p", "top_k", "min_p", "frequency_penalty", "presence_penalty", "seed",
                   "reasoning_effort", "reasoning", "thinking", "prompt_cache_key", "n")


def normalize(body, plan):
    for key in GENERATION_KEYS:
        body.pop(key, None)
    body.update(generation(plan))
    if body.get("tools"):
        # Keep native finish semantics but hide unrelated discovery and reaction tools.
        body["tools"] = [tool for tool in body["tools"]
                         if tool.get("function", {}).get("name", "").lower().endswith("workload")
                         or tool.get("function", {}).get("name") == "finish"]
        if body["tools"]:
            body["tool_choice"] = "auto"
        else:
            raise ConfigError("No benchmark tools found in the request")
    if body.get("stream"):
        body["stream_options"] = {"include_usage": True}


def verify_frame(body, frame, receipt):
    """Require exactly the active observation, after its receipt. No content digests."""
    images = []
    seen = receipt is None
    for message in body["messages"]:
        content = message.get("content")
        if isinstance(content, str):
            seen = seen or receipt in content
        elif isinstance(content, list):
            for part in content:
                if part.get("type") == "text":
                    seen = seen or receipt in part.get("text", "")
                elif part.get("type") == "image_url":
                    if not seen:
                        return False
                    images.append(part.get("image_url"))
    return (len(images) == 1 and isinstance(images[0], dict)
            and images[0].get("url") == "data:image/png;base64," + frame["data"])


def check_decision(run):
    """Count logical Agent turns, excluding retries and the text-only condenser."""
    cfg = run.plan["comparison"]
    decisions = getattr(run, "decisions", 0)
    if decisions >= cfg["max_tool_iterations"]:
        return "iteration_limit"
    if run.w == "alfworld-visual":
        if decisions >= cfg["alfworld_max_decisions"]:
            return "decision_limit"
    run.decisions = decisions + 1
    return None
