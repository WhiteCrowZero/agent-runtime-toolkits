"""Rebuild the dispatch queue from the host's frozen plan and sealed attempts."""

import json
import re
from uuid import uuid4

from ..config import ConfigError
from ..edge.gateway import encode
from .evidence import check_run
from .storage import replace_file, sync_directory


RESUMABLE = {"interrupted", "server_shutdown", "lease_expired", "dispatch_disconnected"}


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
    unreadable = {}
    for case in frozen["cases"]:
        folder = path / case
        if not folder.exists():
            continue
        # UUIDs do not order attempts. A lost index may cover several retries.
        unindexed = [a for a in folder.iterdir() if (case, a.name) not in known
                     and (a / "manifest.json").is_file()]
        for attempt in sorted(unindexed, key=lambda a: (a / "manifest.json").stat().st_mtime_ns):
            if not re.fullmatch("[a-f0-9]{32}", attempt.name) or attempt.is_symlink():
                raise ConfigError("Unexpected archived attempt directory")
            try:
                row = json.loads((attempt / "result.json").read_bytes())
            except (FileNotFoundError, ValueError):
                # No trustworthy index row can be invented. Keep the original files.
                unreadable[case] = attempt.name
                continue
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
                # Keep the original index intact and do not authorize an implicit
                # paid replay. Other pending cases may still be collected.
                rows[case] = dict(item, status="invalid_archive", execution_status="failed",
                                  failure_reason=detail)
            continue
        if not retry_failed and item["status"] not in RESUMABLE:
            rows[case] = item

    if not retry_failed:
        for case, uid in unreadable.items():
            if case not in completed:
                rows[case] = dict(case=case, run_id=uid, status="invalid_archive",
                                  execution_status="failed", failure_reason="unreadable unindexed result")

    rebuilt = b"".join(encode(row) + b"\n" for row in history)
    if original != rebuilt or not index.exists():
        if original:
            (path / f"batch-{uuid4().hex}.jsonl").write_bytes(original)
        replace_file(index, rebuilt)
    return history, rows
