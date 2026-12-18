"""Create an offline, private viewer report using only saved results."""
import argparse
import base64
import json
from pathlib import Path


def is_run(folder):
    return (folder / "result.json").is_file() and any(
        (folder / name).is_file() for name in ("manifest.json", "collector.jsonl")
    )


def run_files(folder):
    for name in ("result.json", "manifest.json", "inputs.json", "collector.jsonl",
                 "system.jsonl", "environment.json", "config.resolved.json"):
        yield folder / name
    for name in ("stderr.log", "stdout.log", "exit.json", "session.jsonl", "events.jsonl", "trajectory.json"):
        yield from folder.glob("instances/*/native/" + name)
    for sub, names in (("trace", ["events", "model-requests", "context-snapshots", "tool-calls"]),
                       ("resources", ["host-samples", "container-samples", "tool-snapshots", "ebpf"])):
        for name in names:
            yield from folder.glob("instances/*/" + sub + "/" + name + ".jsonl")


def score_files(folder):
    for name in ("report.json", "source.json", "ctrf.json", "logs/ctrf.json"):
        yield folder / name


def is_score(folder):
    if folder.parent.parent.parent.name == "scores" or (folder / "source.json").is_file():
        return True
    try:
        data = json.loads((folder / "report.json").read_bytes())
        return isinstance(data, dict) and any(key in data for key in ("score_id", "resolved", "reward"))
    except (ValueError, OSError):
        return False


def collect(directory=None, runs=None, scores=None, only=None):
    """Discover counterparts by archive layout, never by following paths from JSON."""
    run_dirs, score_dirs = set(), set()
    for root in filter(None, (directory, runs)):
        if only != "scores":
            run_dirs.update(f.parent for f in root.rglob("result.json")
                            if f.resolve() == f and is_run(f.parent))
    for root in filter(None, (directory, scores)):
        if only != "runs":
            score_dirs.update(f.parent for f in root.rglob("report.json")
                              if f.resolve() == f and is_score(f.parent))

    if not only and not scores:
        for run in run_dirs:
            base = run.parent.parent
            roots = [base / "scores"]
            if base.name == "runs":
                roots.append(base.parent / "scores")
            for root in roots:
                folder = root / run.parent.name / run.name
                score_dirs.update(f.parent for f in folder.glob("*/report.json") if f.resolve() == f)
    if not only and not runs:
        for score in score_dirs:
            root = score.parent.parent.parent
            if root.name != "scores":
                continue
            ref = score.relative_to(root).parent
            for base in (root.parent, root.parent / "runs"):
                run = base / ref
                if run.resolve() == run and is_run(run):
                    run_dirs.add(run)
                    break

    for kind, folders, files in (("runs", run_dirs, run_files), ("scores", score_dirs, score_files)):
        for folder in sorted(folders):
            for f in sorted(files(folder)):
                if f.is_file() and f.resolve() == f:
                    # Preserve the full reference even if a single score directory was chosen.
                    base = folder.parent.parent if kind == "runs" else folder.parent.parent.parent
                    yield kind + "/" + f.relative_to(base).as_posix(), f


def main():
    p = argparse.ArgumentParser(description="打包已有运行与评分，默认查找对应目录。报告可能包含敏感原始数据，请勿直接公开。")
    p.add_argument("directory", nargs="?", type=Path, help="运行、评分或共同父目录")
    p.add_argument("--runs", type=Path, help="手动指定运行目录")
    p.add_argument("--scores", type=Path, help="手动指定评分目录")
    p.add_argument("--only", choices=("runs", "scores"), help="只打包指定类型，不查找其他目录")
    p.add_argument("-o", "--output", type=Path, default=Path("runtime-report.html"))
    args = p.parse_args()
    if args.directory and (args.runs or args.scores):
        p.error("请使用一个自动识别目录，或用 --runs 和 --scores 指定路径")
    if (args.only == "runs" and args.scores) or (args.only == "scores" and args.runs):
        p.error("--only 与指定目录类型冲突")
    roots = [root.resolve() if root else None for root in (args.directory, args.runs, args.scores)]
    if not any(roots) or any(root and not root.is_dir() for root in roots):
        p.error("请选择有效目录")
    if args.output.exists():
        p.error("输出文件已存在，请指定新文件名")
    if args.output.suffix.lower() != ".html":
        p.error("请指定 .html 文件")
    files = list(collect(*roots, only=args.only))
    if not files:
        p.error("目录中没有受支持的运行或评分")
    template = Path(__file__).with_name("RuntimeViewer.html").read_text(encoding="utf-8")
    start, end = template.split("<!--ARCHIVE-->")
    with args.output.open("x", encoding="utf-8") as out:
        out.write(start + "[")
        for i, (key, f) in enumerate(files):
            if i:
                out.write(",")
            data = [key, base64.b64encode(f.read_bytes()).decode("ascii"), f.stat().st_mtime_ns // 1_000_000]
            out.write(json.dumps(data).replace("<", r"\u003c"))
        out.write("]" + end)
    print(args.output.resolve())


if __name__ == "__main__":
    main()
