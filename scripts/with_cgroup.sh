#!/bin/sh
set -eu
exec /bin/sh "$(dirname "$0")/../src/agent_runtime_toolkits/edge/delegate.sh" "$@"
