#!/bin/sh
# Only the transient unit creation needs sudo. The SDK and agent run as the caller.
set -eu
if [ "$(id -u)" = 0 ]; then
    echo "Run as the unprivileged experiment account." >&2
    exit 2
fi
private_bin=${ART_BWRAP_DIR:-/usr/local/lib/art-edge}
if [ -x "$private_bin/bwrap" ]; then
    export PATH="$private_bin:$PATH"
fi
for arg in "$@"; do
    case "$arg" in
        --help|--plan-only|--upload-only|--upload-only=*) exec .venv/bin/art edge "$@" ;;
    esac
done
if [ -n "${ART_CGROUP_PARENT:-}" ]; then
    exec .venv/bin/art edge "$@"
fi
exec sudo systemd-run --collect --quiet --wait --pipe --same-dir --uid="$(id -un)" \
    --expand-environment=no -p Delegate=yes -p IOAccounting=yes --setenv="PATH=$PATH" \
    /bin/sh -eu -c '
    parent=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
    case "$parent" in /sys/fs/cgroup/system.slice/run-*.service) ;; *) exit 125 ;; esac
    mkdir "$parent/observer"
    echo 0 > "$parent/observer/cgroup.procs"
    echo "+memory +cpu +pids +io" > "$parent/cgroup.subtree_control"
    export ART_CGROUP_PARENT="$parent"
    exec .venv/bin/art edge "$@"
' art-vm "$@"
