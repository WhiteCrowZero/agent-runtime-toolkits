"""Verify small harness tasks using exact independent expectations."""

import argparse
import json
from pathlib import Path


EXPECTED = {
    "inventory-read": {"item_count": 3, "total_units": 14},
    "settings-edit": {"batch_size": 8, "reporting_enabled": True, "profile": "local", "max_rounds": 10},
    "order-summary": {"hardware": 8, "software": 6, "services": 1},
}


def unchanged(path: Path, original: Path) -> bool:
    return path.read_bytes() == original.read_bytes()


def verify(task: str, workspace: Path, final: Path | None) -> bool:
    original = Path(__file__).resolve().parent / task
    if task == "inventory-read":
        if final is None or not unchanged(workspace / "inventory.json", original / "inventory.json"):
            return False
        output = final
    elif task == "settings-edit":
        if sorted(entry.name for entry in workspace.iterdir()) != ["settings.json"]:
            return False
        output = workspace / "settings.json"
    else:
        if not unchanged(workspace / "orders.csv", original / "orders.csv"):
            return False
        output = workspace / "summary.json"
    actual = json.loads(output.read_text(encoding="utf-8"))
    return json.dumps(actual, sort_keys=True) == json.dumps(EXPECTED[task], sort_keys=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=EXPECTED)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--final", type=Path)
    args = parser.parse_args()
    try:
        passed = verify(args.task, args.workspace, args.final)
    except (OSError, ValueError):
        passed = False
    print(json.dumps({"task_id": args.task, "passed": passed}))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
