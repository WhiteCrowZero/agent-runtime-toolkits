"""Copy active v7 archives and their published episode evaluations into a new batch."""

from collections import Counter
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..config import ConfigError
from ..edge.gateway import encode
from ..workloads.base import read
from .evaluation import history, inputs, score_folder, source
from .evidence import check_run, lines, write_lines
from .plan import verify_plan


# All other frozen settings must agree, including the collection and model protocols.
MAPS = ("routes", "task_sets", "catalogs", "scenes", "max_tool_iterations", "mcp_clients")
VISUAL = ("alfworld_observation", "alfworld_oracle")
REBUILT = {*MAPS, *VISUAL, "harnesses", "workloads", "tasks", "cases", "trials_by_case", "coverage",
           "selection", "batch_id", "count", "blocked", "executable", "dsh"}


def consistent(mapping, key, value):
    if mapping.setdefault(key, value) != value:
        raise ConfigError(f"Incompatible merge field: {key}")


def add_case(plan, old, row):
    h, w, task = old["cases"][row["case"]]
    if h not in plan["harnesses"]:
        plan["harnesses"].append(h)
    if w == "alfworld-visual":
        for field in VISUAL:
            if w in plan["workloads"] and plan.get(field) != old.get(field):
                raise ConfigError(f"Incompatible merge field: {field}")
            if field in old:
                plan[field] = old[field]
    if w not in plan["workloads"]:
        plan["workloads"].append(w)
    if task not in plan["tasks"].setdefault(w, []):
        plan["tasks"][w].append(task)
    if h == "dsh":
        consistent(plan, "dsh", old["dsh"])
    for field in ("max_tool_iterations", "mcp_clients"):
        if h in old[field]:
            consistent(plan[field], h, old[field][h])
    # Transport endpoints can differ across A/B pairs. Keep the route with
    # its workload, and retain exact per-run routes in config.resolved.json.
    routes = old["routes"]
    scoped = routes[w] if isinstance(routes[w], dict) else {k: routes[k] for k in ("control", "model", w)}
    consistent(plan["routes"], w, scoped)
    consistent(plan["task_sets"], w, old["task_sets"][w])
    scene = w + "/" + task
    consistent(plan["scenes"], scene, old["scenes"][scene])
    if w not in plan["catalogs"]:
        catalog = old["catalogs"][w]
        plan["catalogs"][w] = dict(catalog, ids=[], full_catalog=False)
    catalog = plan["catalogs"][w]
    for key in ("task_set", "entry", "requires", "aggregate"):
        if catalog.get(key) != old["catalogs"][w].get(key):
            raise ConfigError(f"Incompatible catalog for {w}: {key}")
    catalog["ids"] = plan["tasks"][w]
    stats = plan["coverage"].setdefault(h, {}).setdefault(w, dict(
        candidates=None, selected=0, missing={}, unsupported={}, executable=[], scorable=[], judge=[], completed=0
    ))
    if task not in stats["executable"]:
        stats["selected"] += 1
        stats["executable"].append(task)
        stats["scorable"].append(task)
        if plan["scenes"][scene]["judge"]:
            stats["judge"].append(task)
    case = f"{len(plan['cases']) + 1:06}-{h}-{w}-{row['trial']}"
    plan["cases"][case] = [h, w, task]
    plan["trials_by_case"][case] = old["trials_by_case"][row["case"]]
    return dict(row, case=case, case_id=case, batch_id=plan["batch_id"], reference=case + "/" + row["run_id"])


def prepare(paths):
    plan = dict(batch_id=uuid4().hex, harnesses=[], workloads=[], tasks={}, cases={}, trials_by_case={},
                coverage={}, blocked=0, **{key: {} for key in MAPS})
    jobs, skipped, seen = [], [], set()
    for path in paths:
        old = read(path / "plan.json")
        verify_plan(old)
        active = {row["case"]: row for row in lines(path / "batch.jsonl")}
        if active.keys() - old["cases"].keys():
            raise ConfigError(f"Unknown indexed case in {path}")
        scores = score_folder(path, old, None)
        settings = {k: v for k, v in old.items() if k not in REBUILT}
        if "layout_version" in plan and settings.keys() != (plan.keys() - REBUILT):
            raise ConfigError(f"Incompatible plan fields in {path}")
        for key, value in settings.items():
            consistent(plan, key, value)
        for case in old["cases"]:
            row = active.get(case)
            if row is None:
                skipped.append(str(path / case))
                continue
            uid = row["run_id"]
            if not re.fullmatch("[0-9]{6,}-[a-z0-9-]+", case) or not re.fullmatch("[0-9a-f]{32}", uid):
                raise ConfigError(f"Invalid run identity in {path}")
            root = path / case / uid
            if not root.exists():
                skipped.append(str(root))
                continue
            if uid in seen:
                raise ConfigError(f"Duplicate run: {uid}")
            seen.add(uid)
            if not check_run(path, old, row)["archive_ok"]:
                raise ConfigError(f"Invalid archive: {root}")
            inputs(path, row)
            new = add_case(plan, old, row)
            reports, invalid = history(scores / uid, source(row))
            if invalid or (scores / uid).is_symlink():
                raise ConfigError(f"Invalid episode evaluations: {scores / uid}")
            jobs.append((root, new, scores / uid, [r["evaluation_id"] for r in reports]))
    if not jobs:
        raise ConfigError("No active archives to merge")
    plan.update(count=len(jobs), executable=len(jobs),
                selection=dict(harness=plan["harnesses"], workload=plan["workloads"], task=None))
    return plan, jobs, skipped


def rewrite(path, **fields):
    doc = read(path)
    doc.update(fields)
    path.write_bytes(encode(doc))


def stage(batch, scores, plan, jobs):
    batch.mkdir(mode=0o700)
    (batch / "plan.json").write_bytes(encode(plan))
    write_lines(batch / "batch.jsonl", [job[1] for job in jobs])
    for original, row, evaluations, ids in jobs:
        root = batch / row["reference"]
        shutil.copytree(original, root, symlinks=True)
        (root / "result.json").write_bytes(encode(row))
        for name in ("config.resolved.json", "manifest.json"):
            rewrite(root / name, batch_id=plan["batch_id"])
        rewrite(root / "workload/evaluation-input.json", batch_id=plan["batch_id"], case_id=row["case"])
        if not check_run(batch, plan, row)["archive_ok"]:
            raise ConfigError(f"Merged archive failed verification: {row['case']}")
        inputs(batch, row)
        dest = scores / row["run_id"]
        for eid in ids:
            shutil.copytree(evaluations / eid, dest / eid, symlinks=True)
            for name in ("source.json", "report.json"):
                rewrite(dest / eid / name, **source(row))
        reports, invalid = history(dest, source(row))
        if invalid or len(reports) != len(ids):
            raise ConfigError(f"Merged scores failed verification: {row['case']}")


def merge(batches, output, dry_run=False):
    paths = [p.resolve() for p in batches]
    if output.is_symlink():
        raise ConfigError("Output cannot be a symlink")
    output = output.resolve()
    if output == Path.cwd() or output in Path.cwd().parents:
        raise ConfigError("Output cannot contain the working directory")
    if output.name == "scores" or any(output.is_relative_to(p) for p in paths):
        raise ConfigError("Use a separate output directory outside the source batches")
    backup = None
    if output.exists() and any(output.iterdir()):
        # Only reorganize a parent containing the requested inputs and their scores.
        if not any(p.parent == output for p in paths) or any(
            p not in paths and p.name != "scores" for p in output.iterdir()
        ):
            raise ConfigError(f"Output contains unrelated files: {output}")
        scores = output / "scores"
        if scores.exists():
            local_ids = {read(p / "plan.json")["batch_id"] for p in paths if p.parent == output}
            if scores.is_symlink() or any(p.name not in local_ids for p in scores.iterdir()):
                raise ConfigError(f"Unrelated scores in output: {scores}")
        backup = output.with_name(output.name + ".backup-" + uuid4().hex[:10])
    plan, jobs, skipped = prepare(paths)
    summary = dict(output=str(output), dry_run=dry_run, cases=len(jobs), skipped=skipped,
                   workloads=Counter(row["workload"] for _, row, _, _ in jobs),
                   episode_reports=sum(len(job[3]) for job in jobs))
    if dry_run:
        return dict(summary, backup_required=bool(backup))
    target = score_folder(output, plan, None)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".merge-") as tmp:
        batch, scores = Path(tmp) / "batch", Path(tmp) / "scores"
        stage(batch, scores, plan, jobs)
        if backup:
            output.rename(backup)
            summary["backup"] = str(backup)
        published = False
        try:
            if scores.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                scores.rename(target)
                published = True
            batch.rename(output)
        except BaseException:
            if backup:
                backup.rename(output)
            if published:
                target.rename(scores)
            raise
    return dict(summary, batch_id=plan["batch_id"])
