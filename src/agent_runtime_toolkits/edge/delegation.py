"""Edge runs require a delegated CPU and memory subtree unless explicitly diagnostic."""
import os
from pathlib import Path
import subprocess
import sys

from agent_runtime_toolkits.collectors.scope import validate_scope
from agent_runtime_toolkits.config import ConfigError


def delegate(argv):
    # Pass the display explicitly. The user service has its own environment.
    display = [f"{k}={os.environ[k]}" for k in ("DISPLAY", "XAUTHORITY") if k in os.environ]
    command = ["/bin/sh", Path(__file__).with_name("delegate.sh"), "env", *display,
               sys.executable, "-m", "agent_runtime_toolkits", *argv]
    code = subprocess.run(command).returncode
    if code:
        print("Edge run failed. If delegation failed, use a systemd user session or set "
              "ART_CGROUP_PARENT to a delegated cgroup v2 subtree with +cpu +memory. "
              "Local fixed-response diagnostics only: --diagnostic-root-pid.", file=sys.stderr)
    return code


def parent_for(diagnostic, live):
    if diagnostic:
        if live:
            raise ConfigError("--diagnostic-root-pid only supports fixed responses")
        return None
    parent = os.environ.get("ART_CGROUP_PARENT")
    if not parent:
        raise ConfigError("No cgroup v2 delegation. Use art edge or supply ART_CGROUP_PARENT")
    validate_scope({"parent": parent})
    folder = Path(parent).resolve()
    try:
        enabled = (folder / "cgroup.subtree_control").read_text().split()
    except OSError as exc:
        raise ConfigError(f"Cannot read ART_CGROUP_PARENT: {exc}") from exc
    if not {"cpu", "memory"}.issubset(enabled) or not os.access(folder, os.W_OK):
        raise ConfigError("ART_CGROUP_PARENT needs a writable cgroup v2 delegation with +cpu +memory")
    return str(folder)
