#!/bin/bash
set -euo pipefail
python3 - <<'PY'
import socket

interfaces = sorted(name for _, name in socket.if_nameindex())
if interfaces != ["lo"]:
    raise SystemExit(f"Verifier must have only a loopback interface: {interfaces}")
print("Verifier network interfaces: lo")
PY

mkdir -p /logs/verifier
status=0
python3 -m pytest --ctrf /logs/verifier/ctrf.json /tests/test_outputs.py -rA || status=$?
case "$status" in
    0) printf '1\n' > /logs/verifier/reward.txt ;;
    1) printf '0\n' > /logs/verifier/reward.txt ;;
    *) exit "$status" ;;
esac
