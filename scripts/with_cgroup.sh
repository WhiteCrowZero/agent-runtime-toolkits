#!/bin/sh
# Launch one experiment in a transient, unprivileged systemd delegation.
set -eu
if [ "$#" -eq 0 ]; then
    echo "usage: $0 PROGRAM [ARG...]" >&2
    exit 2
fi
exec systemd-run --user --quiet --wait --pipe --same-dir --expand-environment=no \
    --setenv="PATH=$PATH" -p Delegate=yes /bin/sh -eu -c '
    parent=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
    # Never enable controllers at the root or in a pre-existing session.
    case "$parent" in /sys/fs/cgroup/*/run-*.service) ;; *) exit 125 ;; esac
    mkdir "$parent/observer"
    echo 0 > "$parent/observer/cgroup.procs"
    echo "+memory +cpu +pids" > "$parent/cgroup.subtree_control"
    export ART_CGROUP_PARENT="$parent"
    exec "$@"
' art-delegated "$@"
