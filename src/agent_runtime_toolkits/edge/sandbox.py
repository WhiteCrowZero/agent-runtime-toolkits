"""One mount and PID namespace per native Harness (and Pico input driver)."""

import os
from pathlib import Path
import shutil
import signal
import subprocess

from ..config import ConfigError

HERE = Path(__file__).resolve().parent
POLICY = "bubblewrap-v1"


def base():
    binary = shutil.which("bwrap")
    if not binary:
        raise ConfigError("A requires bubblewrap (bwrap) for Harness file isolation")
    args = [binary, "--unshare-user", "--disable-userns", "--unshare-pid", "--unshare-ipc",
            "--die-with-parent", "--cap-drop", "ALL", "--proc", "/proc", "--remount-ro", "/proc",
            "--dev", "/dev", "--tmpfs", "/tmp"]
    # Never publish the host root, /home, /tmp, /run, /sys, or the full /etc.
    for name in ("bin", "sbin", "lib", "lib32", "lib64"):
        path = Path("/") / name
        if path.is_symlink():
            args.extend(["--symlink", os.readlink(path), str(path)])
        elif path.exists():
            args.extend(["--ro-bind", str(path), str(path)])
        if (Path("/usr") / name).exists():
            args.extend(["--ro-bind", "/usr/" + name, "/usr/" + name])
    for path in ("/usr/share", "/etc/ld.so.cache", "/etc/hosts", "/etc/resolv.conf",
                 "/etc/nsswitch.conf", "/etc/localtime", "/etc/ssl/certs", "/etc/passwd", "/etc/group"):
        if Path(path).exists():
            args.extend(["--ro-bind", path, path])
    return args


def preflight():
    try:
        subprocess.run([*base(), "--remount-ro", "/", "--", "/bin/true"], cwd="/",
                       check=True, timeout=10, capture_output=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ConfigError("A cannot start bubblewrap. Check bwrap version, user namespaces and AppArmor.") from exc


def confined(command, sdk, home, env, cwd):
    """Expose only trusted SDK/runtime inputs and the private writable HOME."""
    args = base()
    executable = Path(command[0])
    if sdk:
        if sdk.is_symlink() or home.is_relative_to(sdk) or sdk.is_relative_to(home):
            raise ConfigError("Use separate real Harness and spool directories")
        # Compiled gateways need only the binary. The other SDKs resolve
        # modules, presets and native dependencies relative to their trees.
        source = executable if executable.name in ("picoclaw-linux-amd64", "zeroclaw") else sdk
        args.extend(["--ro-bind", str(source), str(source)])
        if source == sdk and (sdk / ".git").is_dir() and not (sdk / ".git").is_symlink():
            args.extend(["--tmpfs", str(sdk / ".git"), "--remount-ro", str(sdk / ".git")])
    for name in ("bridge.py", "bridge.mjs", "dsh.mjs", "phase.mjs", "pico.mjs"):
        path = str(HERE / name)
        args.extend(["--ro-bind", path, path])

    if executable.name == "picoclaw-linux-amd64":
        # The observer explicitly stops this long-lived gateway after the driver exits.
        args.append("--as-pid-1")
    if executable.name in ("node", "bun"):
        binary = shutil.which(str(executable), path=env["PATH"])
        if not binary:
            raise ConfigError(f"Missing {executable.name}")
        dest = "/run/art/bin/" + executable.name
        args.extend(["--ro-bind", binary, dest])
        command = [dest, *command[1:]]
    elif executable.name == "python":
        # uv venv interpreters usually link to a separate managed CPython.
        target = executable.resolve(strict=True)
        link = executable.parent / executable.readlink() if executable.is_symlink() else executable
        if link.is_relative_to(sdk) and not target.is_relative_to(sdk):
            link = target
        if not link.is_relative_to(sdk) and link.parent != Path("/usr/bin"):
            prefix = link.parent.parent
            if link.parent.name != "bin" or not (prefix / "lib").is_dir():
                raise ConfigError("Unsupported Harness Python installation")
            args.extend(["--ro-bind", str(target), str(link),
                         "--ro-bind", str(prefix / "lib"), str(prefix / "lib")])
    return [*args, "--bind", str(home), str(home), "--chdir", str(cwd),
            "--setenv", "PATH", "/run/art/bin:/usr/bin:/bin", "--remount-ro", "/", "--", *command]


def stop_gateway(proc):
    """Send TERM to the Go gateway so bwrap reports the native exit status."""
    try:
        children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
        if len(children) == 1 and os.getpgid(int(children[0])) == proc.pid:
            os.kill(int(children[0]), signal.SIGTERM)
            return
    except OSError:
        pass
    proc.terminate()
