"""Read-only archive access shared by the independent scoring processes."""
import json
from pathlib import Path
import sys
from uuid import uuid4

# The per-dataset interpreters do not install the runtime or its SDK dependencies.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_runtime_toolkits.archive.store import RunArchive


def verified_run(path: Path):
    run = path.resolve(strict=True)
    archive = RunArchive.open(run.parents[1], f"{run.parent.name}/{run.name}")
    info = archive.inspect()
    if info["manifest"]["lifecycle"] != "sealed":
        raise ValueError("Run is not sealed")
    inputs = archive._read_json("inputs.json")
    if info["result"].get("submission_status", "saved") != "saved":
        raise ValueError("No complete submission was saved")
    if "submission_type" in inputs:
        expected = {"summary_csv": {"submission/summary.csv"},
                    "app_tar": {"submission/app.tar"},
                    "git_patch": {"submission/model.patch", "submission/baseline.json"}}
        required = expected.get(inputs["submission_type"])
        if not required or not required.issubset(info["manifest"]["artifacts"]):
            raise ValueError("Incomplete submission manifest")
        if not all(archive._file(name).is_file() for name in required):
            raise ValueError("Missing submission file")
    return run, inputs


def new_score(run: Path):
    out = run.parents[1] / "scores" / run.parent.name / run.name / uuid4().hex
    out.mkdir(parents=True, exist_ok=False)
    return out


def open_run(path: Path, dataset: str):
    run, inputs = verified_run(path)
    if inputs["dataset"] != dataset:
        raise ValueError(f"Expected a sealed {dataset} run")
    out = new_score(run)
    (out / "source.json").write_text(json.dumps({"reference": f"{run.parent.name}/{run.name}"}, indent=2) + "\n")
    print(f"Scoring output: {out}", flush=True)
    return run, inputs, out


def finish(out: Path, report: dict):
    report["reward"] = int(report["resolved"])
    report["status"] = "passed" if report["resolved"] else "failed"
    report["score_id"] = out.name
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    return 0 if report["resolved"] else 1
