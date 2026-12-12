"""SWE-bench Lite instances from local Parquet and prebuilt Docker images."""

import csv
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError, validate_id
from agent_runtime_toolkits.harnesses.config import HarnessConfig
from agent_runtime_toolkits.runtimes.docker import DockerError, container_id, docker
from . import Task


def _bridge(python: Path, *args: str) -> dict:
    result = subprocess.run([python, "-IB", Path(__file__).with_name("_swebench.py"), *args],
                            capture_output=True, timeout=60, text=True)
    if result.returncode:
        raise ConfigError(f"SWE-bench {args[0]} failed: {result.stderr.strip()[-800:]}")
    return json.loads(result.stdout)


def _image(root: Path, instance: str) -> str:
    name = "swebench/sweb.eval.x86_64." + instance.lower().replace("__", "_1776_")
    with (root / "first-batch/pulled-images.tsv").open(encoding="utf-8") as stream:
        matches = [r["repo_digests"] for r in csv.DictReader(stream, delimiter="\t")
                   if r["image"] == name + ":latest"]
    if len(matches) != 1 or not re.fullmatch(re.escape(name) + "@sha256:[0-9a-f]{64}", matches[0]):
        raise ConfigError(f"Expected a unique pinned Docker digest for {instance} in first-batch/pulled-images.tsv")
    return matches[0]


def load_swe_lite(config: HarnessConfig, base: Path, spec: dict) -> Task:
    fields = {"schema_version", "experiment_id", "dataset", "task_id", "dataset_root", "test_sha256",
              "task_timeout_s", "model_step_limit", "verifier_timeout_s"}
    if set(spec) != fields or spec["schema_version"] != 1:
        raise ConfigError(f"Invalid Lite config version or fields: {sorted(fields ^ spec.keys())}")
    for key in ("task_timeout_s", "model_step_limit", "verifier_timeout_s"):
        if type(spec[key]) is not int or spec[key] <= 0:
            raise ConfigError(f"{key} must be a positive integer")
    root = (base / spec["dataset_root"]).resolve()
    parquet = root / "data/test-00000-of-00001.parquet"
    if sha256(parquet.read_bytes()).hexdigest() != spec["test_sha256"]:
        raise ConfigError("SWE-bench Lite test file differs from the pinned SHA-256")
    instance = spec["task_id"]
    image = _image(root, instance)
    python = root / ".venv-lite/bin/python"
    try:
        row = _bridge(python, "prepare", str(parquet), instance)
    except subprocess.TimeoutExpired as exc:
        raise ConfigError("SWE-bench task preparation timed out") from exc
    if (row["instance_id"] != instance or not row["problem_statement"].strip()
            or not row["FAIL_TO_PASS"] or not re.fullmatch("[0-9a-f]{40}", row["base_commit"])):
        raise ConfigError(f"Invalid SWE-bench Lite instance {instance}")
    config = replace(config, experiment_id=validate_id(spec["experiment_id"], "experiment_id"),
                     environment_image=image, task_timeout_s=spec["task_timeout_s"],
                     model_step_limit=spec["model_step_limit"])
    script = row.pop("eval_script").encode()
    files = {"instance.json": json.dumps(row, indent=2).encode(), "eval.sh": script}
    inputs = {"dataset": spec["dataset"], "task_id": instance, "split": "test", "repo": row["repo"],
              "base_commit": row["base_commit"], "test_sha256": spec["test_sha256"], "evaluator": "swebench-4.1.0",
              "verifier_timeout_s": spec["verifier_timeout_s"],
              "sha256": {k: sha256(v).hexdigest() for k, v in files.items()}}
    return Task(config, row["problem_statement"], PatchEvaluator(python, spec["verifier_timeout_s"]), inputs,
                container_cwd="/testbed", verifier_image=image, files=files)


@dataclass(frozen=True)
class PatchEvaluator:
    python: Path
    timeout: int

    def evaluate(self, workspace: Path, container: str | None, archive: RunArchive, *,
                 verifier_id: str | None = None) -> str:
        if not container or not verifier_id:
            raise DockerError("Missing task container or verifier image")
        # The image may contain a packaging commit after base_commit. Take the clean
        # image HEAD so permissions and agent-created commits are handled correctly.
        verifier = container_id(docker(
            "run", "-d", "--rm", "--pull", "never", "--network", "none", "--workdir", "/testbed",
            "--label", f"agent-runtime-toolkits.run={archive.run_id}", "--label", "agent-runtime-toolkits.role=verifier",
            "--mount", f"type=bind,source={archive.path / 'task/eval.sh'},target=/eval.sh,readonly",
            "--memory", "2g", "--pids-limit", "256", "--security-opt", "no-new-privileges",
            verifier_id, "sleep", str(self.timeout + 120)))
        try:
            head = docker("exec", verifier, "git", "rev-parse", "HEAD")
            if not re.fullmatch("[0-9a-f]{40}", head):
                raise DockerError("Invalid SWE-bench clean image HEAD")
            archive.write_json("validation/baseline.json", {"image_head": head})
            patch = subprocess.run([
                "docker", "exec", "-w", "/testbed", container_id(container), "sh", "-ec",
                'git add -A && git diff --cached --binary --no-ext-diff "$1" --', "sh", head,
            ], capture_output=True, check=True, timeout=60).stdout
            archive.write_bytes("validation/model.patch", patch)
            if not patch.strip():
                archive.write_json("validation/report.json", {"resolved": False, "reason": "empty_patch"})
                return "failed"
            applied = subprocess.run(["docker", "exec", "-i", verifier, "git", "apply", "--verbose", "-"],
                                     input=patch, capture_output=True, timeout=30)
            archive.write_bytes("validation/apply.log", applied.stdout + applied.stderr)
            if applied.returncode:
                if applied.returncode != 1:
                    raise DockerError(f"Patch application exited with {applied.returncode}")
                archive.write_json("validation/report.json", {"resolved": False, "reason": "patch_rejected"})
                return "failed"
            with (archive.path / "validation/test-output.log").open("wb") as log:
                subprocess.run(["docker", "exec", verifier, "bash", "/eval.sh"], stdout=log,
                               stderr=subprocess.STDOUT, timeout=self.timeout, check=True)
        finally:
            docker("rm", "-f", verifier)
        report = _bridge(self.python, "grade", str(archive.path))
        archive.write_json("validation/report.json", report)
        return "passed" if report["resolved"] else "failed"
