"""Read-only run inputs, append-only score attempts. No Harness imports in evaluator workers."""

from collections import Counter, defaultdict
from contextlib import contextmanager
import fcntl
import json
import re
import subprocess
import time
from uuid import uuid4

from ..config import ConfigError
from ..workloads import REGISTRY
from ..workloads.base import outcome, read
from .plan import model_env, resolve_provider, verify_plan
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


def source(row):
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
    return index, read(root / "native/input.json")


def group_label(settings):
    return json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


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
            if manifest["schema_version"] != 1 or {str(p.relative_to(directory)) for p in paths} != set(manifest["files"]):
                raise ValueError("File list mismatch")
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
                or report["scope"] not in ("episode", "batch")
                or (report["scope"] == "batch") != ("members" in src)
                or not isinstance(report.get("evaluation_cost"), dict)
                or (report["status"] == "completed" and not report["native_metrics"])
                or any(report[k] != v for k, v in src.items())
                or not {"native/result.json", "metrics.schema.json"} <= set(manifest["files"])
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
    src = source(record)
    reports, invalid = history(folder / record["run_id"], src)
    selected, status = select(reports, group)
    record.update(evaluation_status=status, evaluations=reports, invalid_evaluations=invalid)
    if invalid and not reports:
        record.update(evaluation_status="blocked", evaluation_error="Invalid report or source mismatch")
        return
    if selected:
        record.update(evaluation_id=selected["evaluation_id"], native_metrics=selected["native_metrics"])
        judge = selected["evaluator"].get("judge")
        if judge:
            record["judge"] = judge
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
        group=group_label(evaluator),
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
        dict(schema_version=1, files=[str(p.relative_to(stage)) for p in stage.rglob("*") if p.is_file()]),
    )
    stage.rename(folder / uid)
    return report


def evaluator_info(plan, row, index, judge, current=None):
    catalog = plan["catalogs"][row["workload"]]
    return dict(
        type="fixture" if judge and judge["simulated"] else "native",
        entry=catalog["entry"],
        mode=index["mode"],
        task_set=catalog["task_set"],
        judge=judge,
        **({"installed": current} if current else {}),
    )


def publish_online(path, plan, row):
    index, data = inputs(path, row)
    if index["error"] or not data.get("online"):
        return
    folder = score_folder(path, plan, None) / row["run_id"]
    src = source(row)
    with locked(folder):
        if not history(folder, src)[0]:
            publish(folder, src, evaluator_info(plan, row, index, None), lambda: data["online"])


def runtime_info(adapter, root, cache):
    if adapter not in cache:
        source_dir = (root / adapter.ROOT).resolve()
        if not (source_dir / ".venv/bin/python").exists():
            raise FileNotFoundError(source_dir / ".venv/bin/python")
        cache[adapter] = dict(workload=str(adapter.ROOT))
    return cache[adapter]


def judge_settings(plan):
    if plan["mode"] == "fixed_sse":
        return dict(mode="fixed_sse", model="fixture", simulated=True)
    if plan["mode"] != "live":
        raise ConfigError("Unknown batch model mode")
    return dict(mode="live", model=plan["model"], simulated=False, self_judging=True)


def judge_env(plan, env_file, cache):
    if "provider" not in cache:
        model, key = resolve_provider(plan.get("provider_env", {}), env_file)
        if (model.name != plan["model"] or model.base_url != plan.get("provider_url", model.base_url)
                or model.protocol != plan.get("provider_protocol", model.protocol)):
            raise ConfigError("Judge must use the batch Agent model and endpoint")
        cache["provider"] = model_env(model, key)
    return cache["provider"]


def evaluate_one(args, plan, path, scores, row, cache):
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
    src = source(row)
    folder = scores / row["run_id"]
    name = row["workload"]
    adapter = REGISTRY[name]
    root = args.workload_root.resolve()
    if name == "tau2-bench" and (row["task_set"] not in adapter.SETS or index["judge"]):
        return dict(status="unsupported", error="Telecom Solo requires a new batch with telecom_solo_base")
    online = index["mode"] == "online"
    judge = judge_settings(plan) if index["judge"] else None
    paid = bool(judge and not judge["simulated"])
    env = {}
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

    def execute():
        if reason:
            return outcome({}, error=reason) | {"status": "blocked"}
        if online:
            return data["online"]
        return offline(root / adapter.ROOT, name, dict(op="evaluate", data=data, options=judge or {}), env)

    def decide():
        nonlocal reason, env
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
        if paid and not reason:
            try:
                env = judge_env(plan, args.env_file, cache)
            except ConfigError as exc:
                reason = str(exc)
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
        report = publish(folder, src, info, execute, paid=paid and not reason)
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
    rows = lines(path / "batch.jsonl")
    cache, results = {}, []
    requested = set(args.run_id or [])
    if requested - {r["run_id"] for r in rows}:
        raise ConfigError("Unknown run ID")
    # Match edge-report and aggregation. Earlier attempts remain directly
    # addressable, but a retry must not regrade a superseded paid run.
    selected = ([r for r in rows if r["run_id"] in requested] if requested
                else {r["case"]: r for r in rows}.values())
    for row in selected:
        try:
            result = evaluate_one(args, plan, path, scores, row, cache)
        except (*INVALID, subprocess.SubprocessError, ConfigError) as exc:
            result = dict(status="blocked", error=str(exc)[:256])
        results.append(
            dict(
                run_id=row["run_id"],
                case=row["case"],
                workload=row["workload"],
                task_id=row["task_id"],
                requires_llm_judge=plan["scenes"][row["workload"] + "/" + row["task_id"]]["judge"],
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
        if w == "tau2-bench" and plan["task_sets"][w] not in adapter.SETS:
            output.append(dict(desc, status="unsupported", error="Legacy dialogue batch"))
            continue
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
            reports, _ = history(target, source(row))
            selected, _ = select(reports, args.evaluation_group)
            if not selected:
                continue
            uid = selected["evaluation_id"]
            protocol = selected["evaluator"].copy()
            judge = protocol.pop("judge", None)
            if judge:
                judges.add(group_label(judge))
                # One split can contain both rule-only and model-graded tasks.
                # Compare the shared native workload separately from its Judge.
                if "simulated" in judge:
                    protocol.update(type="native", entry=adapter.ENTRY)
            protocols.add(group_label(protocol))
            identities.append(
                dict(
                    run_id=row["run_id"],
                    evaluation_id=uid,
                    trial=row["trial"],
                    group=selected["group"],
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
        info = dict(type="native", entry=adapter.AGGREGATE_ENTRY, installed=installed, mode="batch")
        if judges:
            info["judge"] = json.loads(next(iter(judges)))
            if info["judge"].get("simulated"):
                info["type"] = "fixture"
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
    selected = {(r.get("run_id"), r.get("evaluation_id")) for r in cases}
    reports, _ = history(folder / "_aggregate")
    return [
        r
        for r in reports
        if r["scope"] == "batch"
        and r["batch_id"] == folder.name
        and r.get("members")
        and all((m["run_id"], m["evaluation_id"]) in selected for m in r["members"])
    ]
