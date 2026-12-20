#!/bin/sh
# The user manager creates a new service. Only touch that service's own subtree.
set -eu
if [ "$#" -eq 0 ]; then
    echo "usage: delegate.sh PROGRAM [ARG...]" >&2
    exit 2
fi
exec systemd-run --user --quiet --wait --pipe --same-dir --expand-environment=no \
    --setenv="PATH=$PATH" -p Delegate=yes /bin/sh -eu -c '
    parent=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
    case "$parent" in /sys/fs/cgroup/*/run-*.service) ;; *) exit 125 ;; esac
    mkdir "$parent/observer"
    echo 0 > "$parent/observer/cgroup.procs"
    echo "+memory +cpu +pids" > "$parent/cgroup.subtree_control"
    if grep -qw io "$parent/cgroup.controllers"; then echo +io > "$parent/cgroup.subtree_control"; fi
    export ART_CGROUP_PARENT="$parent"
    exec "$@"
' art-delegated "$@"
