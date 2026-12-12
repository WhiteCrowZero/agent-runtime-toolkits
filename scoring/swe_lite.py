"""Offline bridge executed with the dataset's own Python and SWE-bench 4.1.0."""

from importlib.metadata import version
import json
from pathlib import Path
import argparse
from hashlib import sha256
import subprocess

from common import finish, open_run


def prepare(parquet, instance_id):
    import pyarrow.parquet as pq
    from swebench.harness.constants import MAP_REPO_VERSION_TO_SPECS
    from swebench.harness.test_spec.create_scripts import make_eval_script_list

    columns = ["instance_id", "repo", "version", "base_commit", "problem_statement",
               "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS"]
    rows = pq.read_table(parquet, columns=columns, filters=[("instance_id", "=", instance_id)]).to_pylist()
    if len(rows) != 1:
        raise ValueError(f"Expected exactly one Lite test row for {instance_id}")
    row = rows[0]
    # The image is prebuilt. Generating its setup script would fetch build requirements.
    specs = MAP_REPO_VERSION_TO_SPECS[row["repo"]][row["version"]]
    commands = make_eval_script_list(row, specs, "testbed", "/testbed", row["base_commit"], row["test_patch"])
    row.pop("test_patch")
    row["eval_script_list"] = commands
    for key in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        if isinstance(row[key], str):
            row[key] = json.loads(row[key])
    return row


def test_spec(row):
    from swebench.harness.constants import MAP_REPO_TO_EXT
    from swebench.harness.test_spec.test_spec import TestSpec

    return TestSpec(instance_id=row["instance_id"], repo=row["repo"], version=row["version"],
                    repo_script_list=[], env_script_list=[], eval_script_list=row["eval_script_list"],
                    arch="x86_64", namespace="swebench", docker_specs={}, language=MAP_REPO_TO_EXT[row["repo"]],
                    FAIL_TO_PASS=row["FAIL_TO_PASS"], PASS_TO_PASS=row["PASS_TO_PASS"])


def score(run, inputs, out, parquet):
    from swebench.harness.grading import get_eval_report, get_logs_eval

    if version("swebench") != "4.1.0":
        raise ValueError("The Lite scorer requires swebench==4.1.0")
    if sha256(parquet.read_bytes()).hexdigest() != inputs["test_sha256"]:
        raise ValueError("The test set differs from the one used by the agent")
    spec = test_spec(prepare(parquet, inputs["task_id"]))
    source = run / ("submission" if (run / "submission").exists() else "validation")
    patch = (source / "model.patch").read_bytes()
    if not patch.strip():
        return {"resolved": False, "reason": "empty_patch"}
    (out / "eval.sh").write_text(spec.eval_script)
    image = json.loads((run / "environment.json").read_bytes())["local_image"]["id"]
    head = json.loads((source / "baseline.json").read_bytes())["image_head"]
    name = f"art-lite-score-{out.name}"
    subprocess.run([
        "docker", "run", "-d", "--rm", "--name", name, "--pull", "never", "--network", "none",
        "--workdir", "/testbed", "--memory", "2g", "--pids-limit", "256", "--security-opt", "no-new-privileges",
        "--mount", f"type=bind,source={out / 'eval.sh'},target=/eval.sh,readonly", image, "sleep", "720",
    ], check=True, timeout=30)
    try:
        actual = subprocess.check_output(["docker", "exec", name, "git", "rev-parse", "HEAD"], timeout=20)
        if actual.decode().strip() != head:
            raise ValueError("Clean image HEAD differs from the archived baseline")
        with (out / "apply.log").open("wb") as log:
            applied = subprocess.run(["docker", "exec", "-i", name, "git", "apply", "--verbose", "-"],
                                     input=patch, stdout=log, stderr=subprocess.STDOUT, timeout=30)
        if applied.returncode == 1:
            return {"resolved": False, "reason": "patch_rejected"}
        applied.check_returncode()
        with (out / "test-output.log").open("wb") as log:
            subprocess.run(["docker", "exec", name, "bash", "/eval.sh"], stdout=log,
                           stderr=subprocess.STDOUT, timeout=600, check=True)
    finally:
        subprocess.run(["docker", "rm", "-f", name], timeout=20)
    log = str(out / "test-output.log")
    status, found = get_logs_eval(spec, log)
    if not found or not status:
        raise ValueError("SWE-bench could not parse test results")
    prediction = {"instance_id": spec.instance_id, "model_patch": patch.decode(errors="replace")}
    return get_eval_report(spec, prediction, log, include_tests_status=True)[spec.instance_id]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--parquet", type=Path, default=Path(__file__).resolve().parents[2]
                        / "workloads/swe-bench-lite/data/test-00000-of-00001.parquet")
    args = parser.parse_args()
    run, inputs, out = open_run(args.run, "swe-bench-lite")
    raise SystemExit(finish(out, score(run, inputs, out, args.parquet)))
