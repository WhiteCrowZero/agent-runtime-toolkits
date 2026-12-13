"""Read Lite prompts with PyArrow. No SWE-bench grading package is needed here."""

from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.runtimes.docker import DockerError, container_id, docker
from . import Task, pinned_image


TEST_SHA256 = "7a21f37b8bc179c7db5beeb14e88ac538ba283455c776e6b2535bbfb6e3551b4"


_READ_ROWS = """
import json, sys
import pyarrow.parquet as pq
columns = ["instance_id", "repo", "version", "base_commit", "problem_statement"]
print(json.dumps(pq.read_table(sys.argv[1], columns=columns).to_pylist()))
"""


@lru_cache(maxsize=1)
def _instances(root: Path, digest: str) -> dict:
    parquet = root / "data/test-00000-of-00001.parquet"
    if sha256(parquet.read_bytes()).hexdigest() != digest:
        raise ConfigError("SWE-bench Lite test file differs from the pinned SHA-256")
    try:
        result = subprocess.run([root / ".venv-lite/bin/python", "-IB", "-c", _READ_ROWS, parquet],
                                capture_output=True, timeout=60, text=True)
    except subprocess.TimeoutExpired as exc:
        raise ConfigError("Timed out reading Lite instances") from exc
    if result.returncode:
        raise ConfigError(f"Cannot read Lite instances: {result.stderr[-800:]}")
    rows = json.loads(result.stdout)
    instances = {row["instance_id"]: row for row in rows}
    if len(instances) != len(rows):
        raise ConfigError("Duplicate instance IDs in Lite data")
    return instances


def load_task(config: HarnessConfig, base: Path, spec: dict) -> Task:
    root = (base / spec["dataset_root"]).resolve()
    instance = spec["task_id"]
    image = pinned_image(root, "swebench/sweb.eval.x86_64." + instance.replace("__", "_1776_") + ":latest")
    row = _instances(root, spec["test_sha256"])[instance]
    if not re.fullmatch("[0-9a-f]{40}", row["base_commit"]):
        raise ConfigError(f"Invalid base commit for {instance}")
    files = {"instance.json": json.dumps(row, indent=2).encode()}
    inputs = {"dataset": spec["dataset"], "task_id": instance, "split": "test", "repo": row["repo"],
              "base_commit": row["base_commit"], "test_sha256": spec["test_sha256"]}
    return Task(replace(config, environment_image=image), row["problem_statement"], inputs,
                container_cwd="/testbed", files=files, save_submission=save_submission)


def save_submission(container: str, archive: RunArchive) -> None:
    # Image packaging can add a commit after base_commit. Compare with the clean
    # image HEAD, including any commits made by the agent during its run.
    image = archive._read_json("config.resolved.json")["environment_image"]
    head = docker("run", "--rm", "--pull", "never", "--network", "none", "-w", "/testbed",
                  "--label", f"agent-runtime-toolkits.run={archive.run_id}",
                  image, "git", "rev-parse", "HEAD")
    if not re.fullmatch("[0-9a-f]{40}", head):
        raise DockerError("Invalid SWE-bench clean image HEAD")
    archive.write_json("submission/baseline.json", {"image_head": head})
    temp = archive.path / "submission/model.patch.partial"
    with temp.open("xb") as stream:
        subprocess.run(["docker", "exec", "-w", "/testbed", container_id(container), "sh", "-ec",
                        'git add -A && git diff --cached --binary --no-ext-diff "$1" --', "sh", head],
                       stdout=stream, stderr=subprocess.PIPE, check=True, timeout=60)
    temp.rename(archive.path / "submission/model.patch")
