#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"
exec uv run --locked agent-runtime-toolkits --data-root runs harness run configs/harnesses/mini-swe-agent.toml "$@"
