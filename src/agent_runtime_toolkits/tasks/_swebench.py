"""Offline bridge executed with the dataset's own Python and SWE-bench 4.1.0."""

from importlib.metadata import version
import json
from pathlib import Path
import sys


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


def main():
    if version("swebench") != "4.1.0":
        raise ValueError("The Lite adapter requires swebench==4.1.0")
    if sys.argv[1] == "prepare":
        row = prepare(*sys.argv[2:])
        spec = test_spec(row)
        row.pop("eval_script_list")
        row["eval_script"] = spec.eval_script
        return row
    from swebench.harness.grading import get_eval_report, get_logs_eval

    directory = Path(sys.argv[2])
    row = json.loads((directory / "task/instance.json").read_bytes())
    spec = test_spec({**row, "eval_script_list": []})
    log = str(directory / "validation/test-output.log")
    status, found = get_logs_eval(spec, log)
    if not found or not status:
        raise ValueError("SWE-bench could not parse test results")
    prediction = {"instance_id": spec.instance_id, "model_patch": (directory / "validation/model.patch").read_text()}
    return get_eval_report(spec, prediction, log, include_tests_status=True)[spec.instance_id]


if __name__ == "__main__":
    print(json.dumps(main()))
