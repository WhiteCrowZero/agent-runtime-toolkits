"""Grade archived TB2.1 workspaces with the original pytest suites, offline."""

import argparse
import ast
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import tomllib

from common import TB21_ROOT, finish, open_run
from agent_runtime_toolkits.tasks.tb21 import WORKSPACE_TASKS, workspace_paths

HERE = Path(__file__).resolve().parent
# The remaining tasks need only the existing Python 3.13 / pytest image.
PROFILES = {
    "multi-source-data-merger": "merger",
    "polyglot-c-py": "gcc",
    "circuit-fibsqrt": "gcc",
    "write-compressor": "gcc",
    "winning-avg-corewars": "corewars",
    "build-pmars": "corewars",
    "headless-terminal": "terminal",
    "large-scale-text-editing": "vim",
    "adaptive-rejection-sampler": "sampler",
    "build-cython-ext": "cython",
}


def read_results(name: str, out: Path, expected: int, exit_code: int) -> dict:
    # No writable host mounts. Only read the single regular report from docker cp.
    result = subprocess.run(["docker", "cp", f"{name}:/ctrf.json", "-"],
                            capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError(f"Missing CTRF report: {result.stderr.decode(errors='replace').strip()}")
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        entry = archive.next()
        if not entry or not entry.isfile() or entry.name != "ctrf.json" or entry.size > 16 << 20:
            raise ValueError("Invalid verifier report")
        data = archive.extractfile(entry).read()
    (out / "ctrf.json").write_bytes(data)
    results = json.loads(data)["results"]
    summary = results["summary"]
    passed, failed = summary["passed"], summary["failed"]
    if (not expected or summary["tests"] != expected or passed + failed != expected
            or len(results["tests"]) != expected or bool(failed) != bool(exit_code)):
        raise ValueError("Incomplete or inconsistent TB2.1 test report")
    return summary


def score(run: Path, inputs: dict, task: Path, out: Path) -> dict:
    task_id = inputs["task_id"]
    if task_id not in WORKSPACE_TASKS or inputs["submission_type"] != "app_tar":
        raise ValueError("Expected a supported TB2.1 workspace")
    definition = tomllib.loads((task / "task.toml").read_text())
    if definition["task"]["name"] != f"terminal-bench/{task_id}":
        raise ValueError("Mismatched verifier task")
    timeout = int(definition["verifier"]["timeout_sec"])
    tests = (task / "tests").resolve(strict=True)
    # The first 20 suites consist of plain, non-parametrized test functions.
    tree = ast.parse((tests / "test_outputs.py").read_bytes())
    expected = sum(isinstance(node, ast.FunctionDef) and node.name.startswith("test_") for node in tree.body)
    image = f"agent-runtime-toolkits/tb21-{PROFILES.get(task_id, 'log')}-verifier:1"
    name = f"art-tb21-score-{out.name}"
    command = [
        "docker", "run", "--name", name, "--pull=never", "--network=none",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--cpus=1", "--memory=2g",
        "--pids-limit=256", "--workdir=/",
        "--mount", f"type=bind,source={tests},target=/tests,readonly",
        "--mount", f"type=bind,source={HERE / 'tb21_restore.py'},target=/restore.py,readonly",
    ]
    files = list(workspace_paths(task_id))
    # Keep the private staging directory until docker cp finishes remounting the
    # stopped container. Never change the permissions on sealed submissions.
    with tempfile.TemporaryDirectory() as staging:
        for file in files:
            copy = Path(staging) / file
            shutil.copyfile(run / "submission" / file, copy)
            copy.chmod(0o444)
            command.extend(["--mount", f"type=bind,source={copy},target=/{file},readonly"])
        command.extend([image, "python", "-ISB", "/restore.py", task_id])
        try:
            with (out / "pytest.log").open("wb") as log:
                result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
            if result.returncode not in (0, 1):
                raise RuntimeError(f"Verifier exited with {result.returncode}, see pytest.log")
            summary = read_results(name, out, expected, result.returncode)
        finally:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
    return {"resolved": not result.returncode, "task_id": task_id, "summary": summary,
            "image": image, "timeout_s": timeout, "submission_files": files}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--tb21-root", type=Path, default=TB21_ROOT)
    args = parser.parse_args()
    run, inputs, out = open_run(args.run, "terminal-bench-2.1")
    task = args.tb21_root / "terminal-bench-2-1" / inputs["task_id"]
    raise SystemExit(finish(out, score(run, inputs, task, out)))
