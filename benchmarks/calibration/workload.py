"""Deterministic inputs used to verify the resource collectors."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time


BLOCK = bytes(range(256)) * 256
NETWORK_BYTES = 1024 * 1024
FILE_BYTES = 16 * 1024 * 1024


def emit(case: str, phase: str, **fields: int | str) -> None:
    print(json.dumps({"t_mono_ns": time.monotonic_ns(), "case": case, "phase": phase, **fields}), flush=True)


def cpu(iterations: int) -> None:
    start = time.process_time_ns()
    value = 1
    for _ in range(iterations * 200):
        value = (value * 1664525 + 1013904223) & 0xFFFFFFFF
    emit("cpu", "finished", iterations=iterations, process_cpu_ns=time.process_time_ns() - start,
         operations=iterations * 200)


def memory(hold_s: float) -> None:
    emit("memory", "baseline")
    time.sleep(hold_s)
    size = 64 * 1024 * 1024
    region = bytearray(size)
    for offset in range(0, size, 4096):
        region[offset] = 1
    emit("memory", "holding", touched_bytes=size)
    time.sleep(hold_s)
    del region
    emit("memory", "released")
    time.sleep(hold_s)


def concurrency(hold_s: float) -> None:
    release = threading.Event()
    threads = [threading.Thread(target=release.wait) for _ in range(3)]
    for thread in threads:
        thread.start()
    children = []
    try:
        for _ in range(2):
            children.append(subprocess.Popen(
                (sys.executable, "-c", "import sys,time; time.sleep(float(sys.argv[1]))", str(hold_s + 1)),
            ))
        emit("concurrency", "holding", extra_threads=len(threads), child_processes=len(children))
        time.sleep(hold_s)
    finally:
        release.set()
        for thread in threads:
            thread.join()
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait()
    emit("concurrency", "finished")


def short_children(iterations: int) -> None:
    completed = 0
    for _ in range(4):
        subprocess.run(
            (sys.executable, __file__, "cpu", "--iterations", str(iterations)),
            check=True, stdout=subprocess.DEVNULL,
        )
        completed += 1
    emit("short-children", "finished", child_processes=completed, iterations_per_child=iterations)


def io() -> None:
    with TemporaryDirectory(dir=Path.cwd()) as folder:
        target = Path(folder) / "fixture.bin"
        with target.open("wb") as stream:
            for _ in range(FILE_BYTES // len(BLOCK)):
                stream.write(BLOCK)
            stream.flush()
            os.fsync(stream.fileno())
        with target.open("rb") as stream:
            read_bytes = sum(len(chunk) for chunk in iter(lambda: stream.read(1024 * 1024), b""))
        emit("io", "finished", written_bytes=FILE_BYTES, read_bytes=read_bytes)


def network_server(host: str, port: int) -> None:
    with socket.socket() as listener:
        listener.settimeout(20)
        listener.bind((host, port))
        listener.listen(1)
        emit("network-server", "ready", port=listener.getsockname()[1])
        peer, _ = listener.accept()
        with peer:
            peer.settimeout(10)
            received = 0
            while chunk := peer.recv(len(BLOCK)):
                received += len(chunk)
                if received > NETWORK_BYTES:
                    raise ValueError("Unexpected calibration payload length")
        if received != NETWORK_BYTES:
            raise ValueError("Unexpected calibration payload length")
    emit("network-server", "finished", bytes=received)


def network_client(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=10) as client:
        for _ in range(NETWORK_BYTES // len(BLOCK)):
            client.sendall(BLOCK)
    emit("network-client", "finished", bytes=NETWORK_BYTES)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=(
        "cpu", "memory", "concurrency", "short-children", "io", "network-server", "network-client", "exit-error", "sampling-window", "idle",
    ))
    parser.add_argument("--iterations", type=int)
    parser.add_argument("--hold-s", type=float, default=1.5)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if (args.iterations is not None and args.iterations <= 0) or not 0 < args.hold_s <= 20:
        parser.error("Iterations and hold time must be positive, with hold time at most 20 seconds")
    if args.case == "idle":
        time.sleep(1)
        emit("idle", "finished")
    elif args.case == "cpu":
        cpu(args.iterations or 120000)
    elif args.case == "memory":
        memory(args.hold_s)
    elif args.case == "concurrency":
        concurrency(args.hold_s)
    elif args.case == "short-children":
        short_children(args.iterations or 256)
    elif args.case == "io":
        io()
    elif args.case == "sampling-window":
        time.sleep(12)
        emit("sampling-window", "finished", hold_s=12)
    elif args.case == "exit-error":
        emit("exit-error", "intentional_failure", exit_code=42)
        raise SystemExit(42)
    elif args.case == "network-server":
        network_server(args.host, args.port)
    else:
        network_client(args.host, args.port)


if __name__ == "__main__":
    main()
