"""Measure the Docker container belonging to one locally launched Harbor job."""

from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
from tempfile import gettempdir
from threading import Event
import time

import psutil

from agent_runtime_toolkits.collectors.process_tree import sample_process_tree

from agent_runtime_toolkits.runtimes.docker import (
    DockerError, container_id, container_state, docker, local_image, read_namespace, start_sampler,
)


COLLECTION_INTERVALS = {"minimal": None, "basic": 200, "diagnostic": 50}


@dataclass(frozen=True, slots=True)
class HarborObservation:
    path: Path
    sample_interval_ms: int
    job_id: str
    warnings: tuple[str, ...]


def run_observed_harbor(
    args: tuple[str, ...], env: dict[str, str], root: Path, job_id: str, *, max_seconds: int = 135,
    collection_profile: str = "basic",
) -> tuple[int, HarborObservation]:
    output = root / "harbor-observation" / job_id
    output.mkdir(parents=True, exist_ok=False)
    compose = output / "label.yaml"
    compose.write_text(
        f"services:\n  main:\n    labels:\n      agent-runtime-toolkits.harbor-job: {job_id}\n", encoding="utf-8",
    )
    warnings = []
    image = local_image("python:3.12-slim")
    sampler = None
    detected = False
    period = COLLECTION_INTERVALS[collection_profile]
    interval = period if period is not None else COLLECTION_INTERVALS["basic"]
    with (output / "stdout.log").open("wb") as stdout, (output / "stderr.log").open("wb") as stderr:
        with ThreadPoolExecutor(max_workers=1) as host_collector, subprocess.Popen(
            (*args, "--extra-docker-compose", str(compose)),
            env=env, stdout=stdout, stderr=stderr, cwd=gettempdir(),
        ) as process:
            stop_host_collection = Event()
            host_samples = None
            if period is not None:
                host_samples = host_collector.submit(
                    sample_process_tree, process.pid, output / "host-samples.jsonl", stop_host_collection, interval,
                )
            try:
                deadline = time.monotonic() + max_seconds
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(args, max_seconds)
                    if not detected and not warnings:
                        try:
                            matching = docker(
                                "container", "ls", "--no-trunc",
                                "--filter", f"label=agent-runtime-toolkits.harbor-job={job_id}", "--format", "{{.ID}}",
                            ).splitlines()
                            if len(matching) > 1:
                                raise DockerError("More than one container has the unique Harbor job label")
                            if matching:
                                instance = container_id(matching[0])
                                state = container_state(instance)
                                pid = state.get("Pid")
                                if type(pid) is int and pid > 0:
                                    identifier, _, network = docker(
                                        "container", "inspect", "--format",
                                        "{{.Image}} {{.HostConfig.NetworkMode}}", instance,
                                    ).partition(" ")
                                    if not (identifier and network):
                                        raise DockerError("Harbor container image or network mode is unavailable")
                                    networks = json.loads(docker(
                                        "container", "inspect", "--format", "{{json .NetworkSettings.Networks}}", instance,
                                    ))
                                    (output / "identity.json").write_text(json.dumps({
                                        "docker_container_id": instance, "daemon_pid": pid,
                                        "job_id": job_id, "sample_interval_ms": period,
                                        "workload_image_id": identifier, "network_mode": network,
                                        "networks": sorted(networks or {}),
                                    }) + "\n", encoding="utf-8")
                                    if period is None:
                                        snapshot = read_namespace(image, instance, pid)
                                        (output / "limits.json").write_text(json.dumps(snapshot) + "\n", encoding="utf-8")
                                    else:
                                        sampler = start_sampler(image, instance, pid, str(output), interval, max_seconds, job_id)
                                    detected = True
                        except DockerError as exc:
                            warnings.append(str(exc))
                    time.sleep(0.15)
                exit_code = process.returncode
            finally:
                stop_host_collection.set()
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                try:
                    if host_samples is not None:
                        host_samples.result()
                except (OSError, psutil.Error) as exc:
                    warnings.append(f"Harbor host process sampling failed: {type(exc).__name__}")
                if sampler is not None:
                    (output / "stop-sampling").touch()
                    for _ in range(15):
                        if (output / "sampler-receipt.json").is_file():
                            break
                        time.sleep(0.05)
                    try:
                        docker("container", "rm", "-f", sampler)
                    except DockerError as exc:
                        warnings.append(str(exc))
    if not detected:
        warnings.append("No live Docker container with the Harbor job label was observed")
    return exit_code, HarborObservation(output, interval, job_id, tuple(warnings))
