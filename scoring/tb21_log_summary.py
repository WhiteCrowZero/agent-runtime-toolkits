"""Score only the TB2.1 log-summary-date-ranges CSV in a separate container."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tarfile

from common import finish, open_run


def submission(run: Path) -> bytes | None:
    path = run / "submission/app.tar"
    if not path.exists():
        return (run / "validation/summary.csv").read_bytes()  # Earlier inline runs
    with tarfile.open(path, "r|") as files:
        for item in files:
            if item.name.removeprefix("./") == "app/summary.csv":
                if not item.isfile() or item.size > 65536:
                    return None
                return files.extractfile(item).read()
    return None


def score(run: Path, tests: Path, out: Path) -> dict:
    data = submission(run)
    if data is None:
        return {"resolved": False, "reason": "missing_or_invalid_csv"}
    (out / "summary.csv").write_bytes(data)
    (out / "logs").mkdir()
    name = f"art-log-score-{out.name}"
    command = [
        "docker", "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
        "--read-only", "--tmpfs", "/tmp", "--user", f"{os.getuid()}:{os.getgid()}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "256m", "--pids-limit", "32",
        "--mount", f"type=bind,source={out / 'summary.csv'},target=/app/summary.csv,readonly",
        "--mount", f"type=bind,source={tests.resolve(strict=True)},target=/tests,readonly",
        "--mount", f"type=bind,source={out / 'logs'},target=/logs/verifier",
        "agent-runtime-toolkits/tb21-log-verifier:1", "python", "-B", "-m", "pytest", "-p", "no:cacheprovider",
        "--ctrf", "/logs/verifier/ctrf.json", "/tests/test_outputs.py", "-rA",
    ]
    try:
        with (out / "pytest.log").open("wb") as log:
            result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=900)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        subprocess.run(["docker", "rm", "-f", name])
        raise
    if result.returncode not in (0, 1):
        raise RuntimeError(f"Verifier exited with {result.returncode}, see pytest.log")
    summary = json.loads((out / "logs/ctrf.json").read_bytes())["results"]["summary"]
    if (summary["tests"] != 2 or summary["passed"] + summary["failed"] != 2
            or bool(summary["failed"]) != bool(result.returncode)):
        raise RuntimeError("Incomplete or inconsistent TB2.1 test report")
    return {"resolved": result.returncode == 0, "summary": summary}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--tests", type=Path)
    args = parser.parse_args()
    run, inputs, out = open_run(args.run, "terminal-bench-2.1")
    if inputs["task_id"] != "log-summary-date-ranges":
        parser.error("Only log-summary-date-ranges is supported by this script")
    tests = run / "task/tests"
    if not tests.exists():
        tests = (Path(__file__).resolve().parents[2] / "workloads/terminal-bench-2.1/terminal-bench-2-1"
                 / inputs["task_id"] / "tests")
    raise SystemExit(finish(out, score(run, args.tests or tests, out)))
