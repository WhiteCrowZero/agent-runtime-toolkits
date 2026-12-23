"""Rebuild the dispatch queue from the host's frozen plan and sealed attempts."""

import json
from uuid import uuid4

from ..config import ConfigError
from ..edge.gateway import encode
from .evidence import check_run
from .storage import replace_file, sync_directory


def restore(path, frozen, require_existing, retry_failed):
    plan_file = path / "plan.json"
    index = path / "batch.jsonl"
    if not path.exists():
        if require_existing:
            raise ConfigError("No existing batch for --resume or --retry-failed")
        path.mkdir(mode=0o700, parents=True)
        frozen["batch_id"] = uuid4().hex
        replace_file(plan_file, encode(frozen))
        replace_file(index, b"")
        sync_directory(path.parent)
        return [], {}
    if path.is_symlink() or not plan_file.is_file():
        raise ConfigError("Invalid batch directory")
    saved = json.loads(plan_file.read_bytes())
    frozen["batch_id"] = saved["batch_id"]
    if saved != json.loads(encode(frozen)):
        raise ConfigError("Batch plan changed. Restore the original settings or use a new --output label")

    original = index.read_bytes() if index.exists() else b""
    history = []
    for line in original.splitlines(keepends=True):
        try:
            history.append(json.loads(line))
        except ValueError:
            if line.endswith(b"\n"):
                raise ConfigError("Invalid batch index") from None
            # Power loss during the last append. Recover from the sealed directory below.
    known = {(row["case"], row["run_id"]) for row in history}
    for case in frozen["cases"]:
        folder = path / case
        if not folder.exists():
            continue
        for attempt in sorted(folder.iterdir()):
            if (case, attempt.name) in known or not (attempt / "manifest.json").is_file():
                continue
            try:
                row = json.loads((attempt / "result.json").read_bytes())
            except (OSError, ValueError) as exc:
                raise ConfigError(f"Unreadable unindexed result for {case}. Inspect {attempt.name}") from exc
            if (row["case"], row["run_id"]) != (case, attempt.name):
                raise ConfigError("Unexpected archived attempt identity")
            history.append(row)

    rows = {}
    latest = {}
    completed = set()
    for item in history:
        case = item["case"]
        if case not in frozen["cases"] or item["batch_id"] != frozen["batch_id"]:
            raise ConfigError("Batch index does not match plan")
        # Only an explicitly authorized retry may supersede a damaged archive.
        if case in completed:
            raise ConfigError(f"Conflicting attempts after completion for {case}")
        if item["execution_status"] == "completed" and check_run(path, frozen, item)["archive_ok"]:
            completed.add(case)
        latest[case] = item
    for case, item in latest.items():
        if case in completed:
            rows[case] = item
            continue
        if not check_run(path, frozen, item)["archive_ok"]:
            if not retry_failed:
                root = path / case / item["run_id"]
                missing = [name for name in ("manifest.json", "result.json", "config.resolved.json")
                           if not (root / name).is_file() or not (root / name).stat().st_size]
                detail = f"missing/empty {missing[0]}" if missing else "verification failed"
                raise ConfigError(f"Invalid archive for {case}: {detail}. Inspect before --retry-failed")
            continue
        if not retry_failed and item["status"] not in {
            "interrupted", "server_shutdown", "lease_expired", "dispatch_disconnected"
        }:
            rows[case] = item

    rebuilt = b"".join(encode(row) + b"\n" for row in history)
    if original != rebuilt or not index.exists():
        if original:
            (path / f"batch-{uuid4().hex}.jsonl").write_bytes(original)
        replace_file(index, rebuilt)
    return history, rows
