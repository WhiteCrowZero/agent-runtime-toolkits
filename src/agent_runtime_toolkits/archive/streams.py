"""Lossless storage for high-volume, immutable measurement streams."""

import gzip
import hashlib
import shutil
import time
from pathlib import Path


def open_stream(path: Path):
    compressed = path.with_name(path.name + ".gz")
    if path.is_symlink() or compressed.is_symlink() or (compressed.exists() and path.exists()):
        raise ValueError(f"Ambiguous measurement stream: {path.name}")
    return gzip.open(compressed, "rb") if compressed.is_file() else path.open("rb")


def pack_samples(root: Path, instance: str) -> dict:
    resources = root / "instances" / instance / "resources"
    start = time.monotonic_ns()
    cpu = time.process_time_ns()
    sizes = {}
    for path in (
        root / "system.jsonl",
        resources / "host-samples.jsonl",
        resources / "container-samples.jsonl",
        resources / "tool-snapshots.jsonl",
    ):
        if not path.is_file():
            continue
        target = path.with_name(path.name + ".gz")
        staging = target.with_suffix(".gz.partial")
        with path.open("rb") as raw, gzip.open(staging, "xb", compresslevel=1) as packed:
            shutil.copyfileobj(raw, packed)
        with path.open("rb") as raw, gzip.open(staging, "rb") as check:
            digest = hashlib.file_digest(raw, "sha256").digest()
            if hashlib.file_digest(check, "sha256").digest() != digest:
                raise ValueError("Compressed sample verification failed")
        sizes[path.name] = dict(raw_bytes=path.stat().st_size, stored_bytes=staging.stat().st_size)
        staging.replace(target)
        path.unlink()
    return dict(files=sizes, wall_ns=time.monotonic_ns() - start, cpu_ns=time.process_time_ns() - cpu)
