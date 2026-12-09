"""Fixed smoke payload and independent output expectation."""

from __future__ import annotations

import sys


EXPECTED_OUTPUT = b"496"


def smoke_command() -> tuple[str, ...]:
    return sys.executable, "-m", "agent_runtime_toolkits.adapters.calibration"


if __name__ == "__main__":
    print(sum(range(32)))
