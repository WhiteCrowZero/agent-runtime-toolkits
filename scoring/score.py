"""Score sealed runs, experiments or batches with independent dataset verifiers."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from common import TB21_ROOT, new_score, verified_run, RunArchive
from agent_runtime_toolkits.tasks.tb21 import scorer_for


HERE = Path(__file__).resolve().parent
LITE = HERE.parents[1] / "workloads/swe-bench-lite/.venv-lite/bin/python"


def score(path: Path, lite_python: Path, tb21_root: Path) -> dict:
    run, inputs = verified_run(path)
    task_id = inputs["task_id"]
    options = []
    if inputs.get("dataset") == "terminal-bench-2.1" and (script := scorer_for(task_id)):
        kind = "summary_csv" if script == "tb21_log_summary" else "app_tar"
        python = sys.executable
        options = ["--tb21-root", tb21_root]
    elif inputs.get("dataset") == "swe-bench-lite":
        kind, script, python = "git_patch", "swe_lite", lite_python
    else:
        out = new_score(run)
        report = {"status": "unsupported", "score_id": out.name, "task_id": inputs["task_id"]}
        (out / "report.json").write_text(json.dumps(report) + "\n")
        return report
    if inputs["submission_type"] != kind:
        raise ValueError("Submission type mismatch")
    process = subprocess.run([python, HERE / (script + ".py"), run, *options], capture_output=True, text=True)
    folder = next((line.removeprefix("Scoring output: ") for line in process.stdout.splitlines()
                   if line.startswith("Scoring output: ")), None)
    if not folder:
        raise RuntimeError(f"Scorer failed to start: {process.stderr[-500:]}")
    out = Path(folder)
    report_path = out / "report.json"
    if process.returncode not in (0, 1) or not report_path.is_file():
        (out / "scorer.log").write_text(process.stdout + process.stderr)
        report = {"status": "error", "score_id": out.name, "exit_code": process.returncode,
                  "task_id": task_id, "error": process.stderr.strip().rpartition("\n")[2] or "See scorer.log"}
        report_path.write_text(json.dumps(report) + "\n")
        return report
    report = json.loads(report_path.read_bytes())
    row = {"task_id": task_id, "score_id": out.name, "status": report["status"], "reward": report["reward"]}
    if inputs["dataset"] == "terminal-bench-2.1" and "summary" in report:
        row.update(passed_tests=report["summary"]["passed"], total_tests=report["summary"]["tests"])
    return row


def runs(path: Path):
    path = path.resolve(strict=True)
    if (path / "manifest.json").is_file():
        yield {}, path
        return
    if path.parent.name != "batches":
        children = sorted(p.parent for p in path.glob("*/manifest.json") if not p.parent.is_symlink())
        if not children:
            raise ValueError("Expected a run, an experiment or a batches/<batch_id> directory")
        for child in children:
            yield {}, child
        return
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


def score_path(path: Path, lite_python: Path, tb21_root: Path):
    code = 0
    for meta, run in runs(path):
        if run is None:
            report = {"status": "not_saved"}
        else:
            meta["reference"] = f"{run.parent.name}/{run.name}"
            try:
                report = score(run, lite_python, tb21_root)
            except (ValueError, KeyError, OSError, RuntimeError) as exc:
                report = {"status": "error", "error": str(exc)}
                # Keep preflight failures outside the sealed run as well.
                if (run / "manifest.json").is_file():
                    out = new_score(run)
                    report.update(score_id=out.name, reference=meta["reference"])
                    (out / "report.json").write_text(json.dumps(report) + "\n")
        print(json.dumps({**meta, **report}), flush=True)
        code = max(code, {"passed": 0, "failed": 1}.get(report["status"], 2))
    return code


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path, nargs="+", help="Run, experiment or batches/<batch_id> directory")
    parser.add_argument("--tb21-root", type=Path, default=TB21_ROOT, help="Dataset root containing terminal-bench-2-1/")
    parser.add_argument("--lite-python", type=Path, default=LITE)
    args = parser.parse_args()
    code = 0
    for path in args.path:
        try:
            code = max(code, score_path(path, args.lite_python, args.tb21_root))
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            print(json.dumps({"path": str(path), "status": "error", "error": str(exc)}), flush=True)
            code = 2
    return code


if __name__ == "__main__":
    raise SystemExit(main())
