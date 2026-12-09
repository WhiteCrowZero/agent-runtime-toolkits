"""Independent verification of calibration outputs."""

import argparse
import json
from pathlib import Path


EXPECTED = {
    "memory": {"touched_bytes": 67108864},
    "concurrency": {"extra_threads": 3, "child_processes": 2},
    "short-children": {"child_processes": 4},
    "io": {
        "written_bytes": 16777216, "read_bytes": 16777216,
        "digest": "341aacac661ccb210720bedaa9ead5d668fe5ea41a73532fc147c71e34040df1",
    },
    "network-client": {"bytes": 1048576},
    "sampling-window": {"hold_s": 12},
    "network-server": {
        "bytes": 1048576, "digest": "fbbab289f7f94b25736c58be46a994c441fd02552cc6022352e3d86d2fab7c83",
    },
}


def verify(case: str, events: list[dict], iterations: int) -> bool:
    selected = [event for event in events if event.get("case") == case]
    if case == "memory":
        return [event.get("phase") for event in selected] == ["baseline", "holding", "released"] and (
            selected[1].get("touched_bytes") == EXPECTED["memory"]["touched_bytes"]
        )
    if not selected or selected[-1].get("phase") != "finished":
        return False
    event = selected[-1]
    if case == "cpu":
        elapsed = event.get("process_cpu_ns")
        digest = event.get("digest")
        return (
            event.get("iterations") == iterations and type(elapsed) is int and elapsed > 0
            and digest == "7daca2095d0438260fa849183dfc67faa459fdf4936e1bc91eec6b281b27e4c2"
        )
    if case == "concurrency":
        if len(selected) != 2 or selected[0].get("phase") != "holding":
            return False
        event = selected[0]
    return all(event.get(name) == expected for name, expected in EXPECTED[case].items())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=("cpu", *EXPECTED))
    parser.add_argument("output", type=Path)
    parser.add_argument("--iterations", type=int, default=120000)
    args = parser.parse_args()
    try:
        events = [json.loads(line) for line in args.output.read_text(encoding="utf-8").splitlines() if line]
        passed = all(isinstance(event, dict) for event in events) and verify(args.case, events, args.iterations)
    except (OSError, ValueError):
        passed = False
    print(json.dumps({"case": args.case, "passed": passed}))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
