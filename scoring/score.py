"""Dispatch one sealed dataset run or a batch to a separate scorer interpreter."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from common import new_score, verified_run, RunArchive


HERE = Path(__file__).resolve().parent
LITE = HERE.parents[1] / "workloads/swe-bench-lite/.venv-lite/bin/python"


def score(path: Path, lite_python: Path = LITE) -> dict:
    run, inputs, hashes = verified_run(path)
    if not hashes:
        raise ValueError("Archive has no submission hashes. Use the legacy dataset script explicitly.")
    if inputs.get("dataset") == "terminal-bench-2.1" and inputs.get("task_id") == "log-summary-date-ranges":
        kind, script, python = "summary_csv", "tb21_log_summary", sys.executable
    elif inputs.get("dataset") == "swe-bench-lite":
        kind, script, python = "git_patch", "swe_lite", lite_python
    else:
        out = new_score(run)
        report = {"status": "unsupported", "score_id": out.name, "task_id": inputs["task_id"]}
        (out / "report.json").write_text(json.dumps(report) + "\n")
        return report
    if inputs.get("submission_type") != kind or inputs.get("scorer") != script:
        raise ValueError("Submission type or scorer mismatch")
    process = subprocess.run([python, HERE / (script + ".py"), run], capture_output=True, text=True)
    folder = next((line.removeprefix("Scoring output: ") for line in process.stdout.splitlines()
                   if line.startswith("Scoring output: ")), None)
    if not folder:
        raise RuntimeError(f"Scorer failed to start: {process.stderr[-500:]}")
    out = Path(folder)
    report_path = out / "report.json"
    if process.returncode not in (0, 1) or not report_path.is_file():
        (out / "scorer.log").write_text(process.stdout + process.stderr)
        report = {"status": "error", "score_id": out.name, "exit_code": process.returncode}
        report_path.write_text(json.dumps(report) + "\n")
        return report
    report = json.loads(report_path.read_bytes())
    return {key: report[key] for key in ("score_id", "status", "reward")}


def runs(path: Path):
    path = path.resolve(strict=True)
    if (path / "manifest.json").is_file():
        yield {}, path
        return
    if path.parent.name != "batches":
        raise ValueError("Expected a run or a batches/<batch_id> directory")
    with (path / "attempts.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            meta = {"seq": row["seq"], "warmup": row["warmup"]}
            if not row.get("reference") or row.get("submission_status") != "saved":
                yield meta, None
                continue
            archive = RunArchive.open(path.parents[2], row["reference"])
            if archive.experiment_id != path.parents[1].name:
                raise ValueError("Batch references a different experiment")
            yield meta, archive.path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--lite-python", type=Path, default=LITE)
    args = parser.parse_args()
    code = 0
    for meta, run in runs(args.path):
        if run is None:
            report = {"status": "not_saved"}
        else:
            meta["reference"] = f"{run.parent.name}/{run.name}"
            try:
                report = score(run, args.lite_python)
            except (ValueError, KeyError, OSError, RuntimeError) as exc:
                report = {"status": "error", "error": str(exc)}
        print(json.dumps({**meta, **report}), flush=True)
        code = max(code, {"passed": 0, "failed": 1}.get(report["status"], 2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
