"""Read a sealed run and keep each scoring attempt outside it."""
import json
from pathlib import Path
from uuid import uuid4


def open_run(path: Path, dataset: str):
    run = path.resolve(strict=True)
    manifest = json.loads((run / "manifest.json").read_bytes())
    inputs = json.loads((run / "inputs.json").read_bytes())
    if manifest["lifecycle"] != "sealed" or inputs["dataset"] != dataset:
        raise ValueError(f"Expected a sealed {dataset} run")
    result = json.loads((run / "result.json").read_bytes())
    if "submission_status" in result and result["submission_status"] != "saved":
        raise ValueError("No complete submission was saved")
    out = run.parents[1] / "scores" / run.parent.name / run.name / uuid4().hex
    out.mkdir(parents=True, exist_ok=False)
    print(f"Scoring output: {out}", flush=True)
    return run, inputs, out


def finish(out: Path, report: dict):
    report["reward"] = int(report["resolved"])
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    return 0 if report["resolved"] else 1
