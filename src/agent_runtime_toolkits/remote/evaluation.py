"""Read-only run inputs, append-only score attempts. No Harness imports in evaluator workers."""

from collections import Counter, defaultdict
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

from ..config import ConfigError
from ..edge.model import _dotenv
from ..workloads import REGISTRY
from ..workloads.base import files, fingerprint, outcome, read, sha, version
from .plan import verify_plan
from .scenes import offline

INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError)
ID = re.compile("[a-f0-9]{32}")


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def score_folder(path, plan, root):
    folder = (root or path.parent / "scores").resolve() / plan["batch_id"]
    if folder.is_symlink() or folder.resolve().is_relative_to(path.resolve()):
        raise ConfigError("Scores must be outside the run archive")
    return folder


def source(path, row):
    root = path / row["reference"]
    return {
        k: row[k]
        for k in (
            "batch_id",
            "case_id",
            "run_id",
            "reference",
            "workload",
            "task_id",
            "harness",
            "task_set",
            "split",
            "trial",
            "seed",
        )
    } | {
        "manifest_sha256": sha((root / "manifest.json").read_bytes()),
        "input_sha256": sha((root / "workload/evaluation-input.json").read_bytes()),
    }


def inputs(path, row):
    root = path / row["reference"] / "workload"
    index = read(root / "evaluation-input.json")
    if (
        index["schema_version"] != 1
        or index["mode"] not in ("online", "offline")
        or any(index[k] != row[k] for k in ("workload", "task_id", "run_id", "batch_id", "case_id"))
    ):
        raise ValueError("Input identity mismatch")
    payload = (root / "native/input.json").read_bytes()
    if index["files"] != {"native/input.json": sha(payload)}:
        raise ValueError("Input digest mismatch")
    return index, json.loads(payload)


def history(folder, expected=None):
    """The published directories are the index. Ignore staging and quarantine mismatches."""
    reports, invalid = [], []
    for directory in sorted(folder.glob("*")):
        if not ID.fullmatch(directory.name):
            continue
        try:
            if directory.is_symlink() or any(p.is_symlink() for p in directory.rglob("*")):
                raise ValueError("Symlink")
            manifest = read(directory / "manifest.json")
            paths = [p for p in directory.rglob("*") if p.is_file() and p != directory / "manifest.json"]
            if manifest["schema_version"] != 1 or files(directory, paths) != manifest["files"]:
                raise ValueError("Digest mismatch")
            src = read(directory / "source.json")
            if expected is not None and src != expected:
                raise ValueError("Wrong source")
            report = read(directory / "report.json")
            if (
                report["schema_version"] != 1
                or report["evaluation_id"] != directory.name
                or report["status"] not in {"failed", "completed", "blocked", "unsupported"}
                or not isinstance(report["native_metrics"], dict)
                or not isinstance(report["finished_ns"], int)
                or report["group"] != fingerprint(report["evaluator"])
                or report["scope"] not in ("episode", "batch")
                or (report["scope"] == "batch") != ("members" in src)
                or not isinstance(report.get("evaluation_cost"), dict)
                or (report["status"] == "completed" and not report["native_metrics"])
                or any(report[k] != v for k, v in src.items())
                or not {"native/result.json", "metrics.schema.json"} <= manifest["files"].keys()
            ):
                raise ValueError("Invalid report")
            reports.append(report)
        except INVALID:
            invalid.append(directory.name)
    reports.sort(key=lambda r: (r["finished_ns"], r["evaluation_id"]))
    return reports, invalid


def select(reports, group=None):
    complete = [r for r in reports if r["status"] == "completed" and (not group or r["group"] == group)]
    if len({r["group"] for r in complete}) > 1:
        return None, "selection_required"
    if complete:
        return complete[-1], "completed"
    matching = [r for r in reports if not group or r["group"] == group]
    return None, matching[-1]["status"] if matching else "pending"


def attach(path, folder, record, group):
    src = source(path, record)
    record["manifest_sha256"] = src["manifest_sha256"]
    reports, invalid = history(folder / record["run_id"], src)
    selected, status = select(reports, group)
    record.update(evaluation_status=status, evaluations=reports, invalid_evaluations=invalid)
    if invalid and not reports:
        record.update(evaluation_status="blocked", evaluation_error="Invalid report or source mismatch")
        return
    if selected:
        record.update(evaluation_id=selected["evaluation_id"], native_metrics=selected["native_metrics"])
    elif not reports:
        try:
            index, _ = inputs(path, record)
            if index["error"]:
                record.update(evaluation_status="blocked", evaluation_error=index["error"])
        except INVALID as exc:
            record.update(evaluation_status="blocked", evaluation_error=str(exc))


def schema(workload, metrics, scope):
    fields = []

    def visit(value, pointer):
        if isinstance(value, dict):
            for name, child in value.items():
                visit(child, pointer + "/" + str(name).replace("~", "~0").replace("/", "~1"))
            return
        kind = {int: "number", float: "number", bool: "boolean", list: "array", str: "string"}
        fields.append(
            dict(
                key=pointer[1:],
                source="/native_metrics" + pointer,
                scope=scope,
                type=kind.get(type(value), "null"),
                aggregation="native_only",
            )
        )

    visit(metrics, "")
    return dict(schema_version=1, workload=workload, metrics=fields)


@contextmanager
def locked(folder):
    if folder.is_symlink() or (folder / ".lock").is_symlink():
        raise ValueError("Unsafe score directory")
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def publish(folder, src, evaluator, execute, *, paid=False, scope="episode"):
    uid = uuid4().hex
    stage = folder / (".pending-" + uid)
    stage.mkdir(mode=0o700)
    started = time.time_ns()
    write(stage / "source.json", src)
    write(stage / "attempt.json", dict(evaluation_id=uid, started_ns=started, paid=paid, evaluator=evaluator))
    try:
        result = execute()
        if result["status"] == "completed" and not result["native_metrics"]:
            raise ValueError("No metrics returned")
    except Exception as exc:
        result = outcome({}, error=type(exc).__name__)
    finished = time.time_ns()
    (stage / "native").mkdir()
    write(stage / "native/result.json", result["native"])
    metrics = result["native_metrics"]
    write(stage / "metrics.schema.json", schema(src["workload"], metrics, scope))
    report = dict(
        src,
        schema_version=1,
        evaluation_id=uid,
        scope=scope,
        evaluator=evaluator,
        group=fingerprint(evaluator),
        config_sha256=fingerprint(evaluator),
        started_ns=started,
        finished_ns=finished,
        status=result["status"],
        error=result.get("error"),
        native_metrics=metrics,
        native_artifacts=["native/result.json"],
        evaluation_cost=dict(
            wall_ns=finished - started,
            requests=result.get("requests"),
            estimated_usd=None,
            worker=result.get("resources"),
        ),
    )
    if paid and report["status"] == "failed":
        report["review_required"] = True
    write(stage / "report.json", report)
    write(
        stage / "manifest.json",
        dict(schema_version=1, files=files(stage, [p for p in stage.rglob("*") if p.is_file()])),
    )
    stage.rename(folder / uid)
    return report


def evaluator_info(plan, row, index, judge, current=None):
    catalog = plan["catalogs"][row["workload"]]
    return dict(
        type="native",
        entry=catalog["entry"],
        mode=index["mode"],
        adapter_sha256=catalog["adapter_sha256"],
        version=catalog["version"],
        dataset_sha256=catalog["content_sha256"],
        task_set=catalog["task_set"],
        judge=judge,
        **({"installed": current} if current else {}),
    )


def publish_online(path, plan, row):
    index, data = inputs(path, row)
    if index["error"] or not data.get("online"):
        return
    folder = score_folder(path, plan, None) / row["run_id"]
    src = source(path, row)
    with locked(folder):
        if not history(folder, src)[0]:
            publish(folder, src, evaluator_info(plan, row, index, None), lambda: data["online"])


def runtime_info(adapter, root, cache):
    if adapter not in cache:
        source_dir = (root / adapter.ROOT).resolve()
        if not (source_dir / ".venv/bin/python").exists():
            raise FileNotFoundError(source_dir / ".venv/bin/python")
        cache[adapter] = dict(
            version=version(source_dir), adapter_sha256=sha(Path(adapter.__file__).read_bytes())
        )
    return cache[adapter]


def judge_settings(adapter, data, values):
    models = [m.strip() for m in values.get("ART_JUDGE_MODELS", "").split(",") if m.strip()]
    base = values.get("ART_JUDGE_BASE_URL", "https://api.openai.com/v1")
    if not base.startswith("https://") or any(c in base for c in "@?#"):
        raise ConfigError("Require HTTPS Judge base without credentials or query")
    settings = adapter.judge_config(data, models)
    settings["base_url"] = base
    return settings


def evaluate_one(args, plan, path, scores, row, values, cache):
    from .evidence import check_run

    if not check_run(path, plan, row)["archive_ok"]:
        failure = "Run archive failed verification"
        if (
            row["case"] in plan["cases"]
            and re.fullmatch("[0-9]{6,}-[a-z0-9-]+", row["case"])
            and ID.fullmatch(row["run_id"])
        ):
            folder = path / row["case"] / row["run_id"]
            for key in ("manifest.json", "workload/evaluation-input.json", "workload/native/input.json"):
                if not (folder / key).is_file():
                    failure = "Missing " + key
                    break
        return dict(status="blocked", error=failure)
    index, data = inputs(path, row)
    src = source(path, row)
    folder = scores / row["run_id"]
    name = row["workload"]
    adapter = REGISTRY[name]
    root = args.workload_root.resolve()
    online = index["mode"] == "online"
    judge = judge_settings(adapter, data, values) if index["judge"] else None
    current, unavailable = None, None
    if not online:
        try:
            current = runtime_info(adapter, root, cache)
        except (OSError, subprocess.SubprocessError) as exc:
            unavailable = str(exc)
    info = evaluator_info(plan, row, index, judge, current)
    if online and args.reevaluate:
        return dict(status="unsupported", error="Online-only result cannot be recomputed")
    reason = index["error"] or unavailable
    if not reason and online and not data.get("online"):
        reason = "Missing live result"
    if not reason and judge:
        if plan.get("mode") != "live":
            reason = "Model judging requires a live batch"
        elif not values.get("ART_JUDGE_API_KEY") or not judge["ready"]:
            reason = "Missing ART_JUDGE_API_KEY or incorrect ART_JUDGE_MODELS"

    def execute():
        if reason:
            return outcome({}, error=reason) | {"status": "blocked"}
        if online:
            return data["online"]
        env = {}
        if judge:
            env = dict(
                OPENAI_API_KEY=values["ART_JUDGE_API_KEY"],
                OPENAI_BASE_URL=judge["base_url"],
                OPENAI_API_BASE=judge["base_url"],
            )
        return offline(root / adapter.ROOT, name, dict(op="evaluate", data=data, options=judge or {}), env)

    def decide():
        reports, invalid = history(folder, src)
        if invalid:
            return dict(status="blocked", error="Invalid report or source mismatch")
        for pending in folder.glob(".pending-*"):
            attempt = pending / "attempt.json"
            if attempt.exists():
                info_attempt = read(attempt)
                if (
                    info_attempt["paid"]
                    and not args.reevaluate
                    and not any(r["finished_ns"] > info_attempt["started_ns"] for r in reports)
                ):
                    return dict(
                        status="blocked", error="Interrupted Judge attempt. Review before --reevaluate"
                    )
        if reports and reports[-1].get("review_required") and not args.reevaluate:
            return dict(status="blocked", error="Check Judge billing before explicit --reevaluate")
        valid = [r for r in reports if r["status"] == "completed"]
        if valid and not args.reevaluate and not args.retry_failed:
            return dict(status="reused", evaluation_ids=[r["evaluation_id"] for r in valid])
        if args.retry_failed and (not reports or reports[-1]["status"] not in ("failed", "blocked")):
            return dict(status="skipped")
        if reports and not args.retry_failed and not args.reevaluate:
            if reports[-1]["status"] != "blocked" or reason:
                return dict(
                    status=reports[-1]["status"],
                    reused=True,
                    error=reports[-1].get("error"),
                    judge=judge if args.plan_only else None,
                )
        if args.plan_only:
            return dict(
                status="blocked" if reason else "pending",
                error=reason,
                judge=judge,
                mode=index["mode"],
                estimated_usd=None,
            )
        report = publish(folder, src, info, execute, paid=bool(judge and not reason))
        return dict(
            status=report["status"],
            evaluation_id=report["evaluation_id"],
            error=report["error"],
            judge=judge if not reason else None,
        )

    if args.plan_only:
        return decide()
    with locked(folder):
        return decide()


def evaluate(args):
    from .evidence import lines

    path = args.batch.resolve()
    plan = read(path / "plan.json")
    verify_plan(plan)
    scores = score_folder(path, plan, args.scores_root)
    values = {}
    if plan.get("mode") == "live":
        values = (_dotenv(args.env_file) if args.env_file else {}) | os.environ
    rows = lines(path / "batch.jsonl")
    cache, results = {}, []
    requested = set(args.run_id or [])
    if requested - {r["run_id"] for r in rows}:
        raise ConfigError("Unknown run ID")
    for row in rows:
        if requested and row["run_id"] not in requested:
            continue
        try:
            result = evaluate_one(args, plan, path, scores, row, values, cache)
        except (*INVALID, subprocess.SubprocessError, ConfigError) as exc:
            result = dict(status="blocked", error=str(exc)[:256])
        results.append(
            dict(
                run_id=row["run_id"],
                case=row["case"],
                workload=row["workload"],
                task_id=row["task_id"],
                **result,
            )
        )
    aggregate = []
    if args.aggregate and not args.plan_only:
        aggregate = build_aggregates(args, plan, path, rows, scores, cache)
    return dict(
        batch_id=plan["batch_id"],
        plan_only=args.plan_only,
        planned=plan["count"],
        statuses=dict(Counter(r["status"] for r in results)),
        runs=results,
        aggregates=aggregate,
        judge_runs=sum(bool(r.get("judge")) for r in results),
        estimated_usd=None,
    )


def build_aggregates(args, plan, path, rows, scores, cache):
    from .evidence import check_run

    latest = {r["case"]: r for r in rows}
    groups = defaultdict(list)
    for case, (h, w, task) in plan["cases"].items():
        scene = plan["scenes"][w + "/" + task]
        groups[h, w, scene.get("domain"), scene["split"]].append(case)
    output = []
    for (h, w, domain, split), cases in groups.items():
        desc = dict(
            batch_id=plan["batch_id"], workload=w, harness=h, domain=domain, split=split, planned=len(cases)
        )
        adapter = REGISTRY[w]
        if not hasattr(adapter, "aggregate"):
            output.append(dict(desc, status="unsupported"))
            continue
        members, identities = [], []
        protocols, judges = set(), set()
        for case in cases:
            row = latest.get(case)
            if not row or not check_run(path, plan, row)["archive_ok"]:
                continue
            target = scores / row["run_id"]
            reports, _ = history(target, source(path, row))
            selected, _ = select(reports, args.evaluation_group)
            if not selected:
                continue
            uid = selected["evaluation_id"]
            protocol = selected["evaluator"].copy()
            judge = protocol.pop("judge", None)
            protocols.add(fingerprint(protocol))
            if judge:
                judges.add(fingerprint(judge))
            identities.append(
                dict(
                    run_id=row["run_id"],
                    evaluation_id=uid,
                    trial=row["trial"],
                    group=selected["group"],
                    manifest_sha256=selected["manifest_sha256"],
                )
            )
            members.append(
                dict(
                    task_id=row["task_id"],
                    input=inputs(path, row)[1],
                    metrics=selected["native_metrics"],
                    native=read(target / uid / "native/result.json"),
                )
            )
        if len(members) != len(cases) or len(protocols) > 1 or len(judges) > 1:
            output.append(
                dict(desc, status="blocked", available=len(members), error="Need complete compatible group")
            )
            continue
        try:
            installed = runtime_info(adapter, args.workload_root.resolve(), cache)
        except (OSError, subprocess.SubprocessError) as exc:
            output.append(dict(desc, status="blocked", error=str(exc)))
            continue
        info = dict(type="native", entry=adapter.AGGREGATE_ENTRY, version=installed, mode="batch")
        folder = scores / "_aggregate"
        src = dict(desc, members=identities)
        with locked(folder):
            old, _ = history(folder)
            previous = next(
                (
                    r
                    for r in old
                    if r["members"] == identities and r["status"] == "completed" and r["evaluator"] == info
                ),
                None,
            )
            result = previous or publish(
                folder,
                src,
                info,
                lambda: offline(
                    args.workload_root.resolve() / adapter.ROOT, w, dict(op="aggregate", members=members), {}
                ),
                scope="batch",
            )
        output.append(dict(desc, status=result["status"], evaluation_id=result["evaluation_id"]))
    return output


def aggregates(folder, cases):
    selected = {(r.get("run_id"), r.get("evaluation_id"), r.get("manifest_sha256")) for r in cases}
    reports, _ = history(folder / "_aggregate")
    return [
        r
        for r in reports
        if r["scope"] == "batch"
        and r["batch_id"] == folder.name
        and r.get("members")
        and all((m["run_id"], m["evaluation_id"], m["manifest_sha256"]) in selected for m in r["members"])
    ]
