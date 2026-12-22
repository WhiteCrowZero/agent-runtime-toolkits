"""Package one Edge v7 batch and matching scores for private offline viewing."""
import argparse
import base64
import json
import re
from pathlib import Path


def files(root, *, frames=False):
    for path in sorted(root.rglob("*")):
        frame = frames and re.fullmatch(r"[^/]+/[^/]+/media/frame_[0-9]{6}\.png", path.relative_to(root).as_posix())
        if not (frame or path.suffix in (".json", ".jsonl")) or not path.is_file():
            continue
        if path.resolve() != path or any(s.startswith(".") for s in path.relative_to(root).parts):
            continue
        yield path


def collect(directory, scores=None):
    plan = directory / "plan.json"
    if not plan.is_file() or plan.resolve() != plan:
        raise ValueError("请选择含 plan.json 的批次目录")
    meta = json.loads(plan.read_bytes())
    batch = meta.get("batch_id")
    if meta.get("layout_version") != 7 or not isinstance(batch, str) or not re.fullmatch(r"[\w-]+", batch):
        raise ValueError("需要有效的 Edge v7 批次")
    for path in files(directory, frames=True):
        rel = path.relative_to(directory)
        if rel.as_posix() in ("plan.json", "batch.jsonl") or (
            len(rel.parts) >= 3 and rel.parts[0] in meta["cases"]
            and (directory / rel.parts[0] / rel.parts[1] / "result.json").is_file()
        ):
            yield directory.name + "/" + rel.as_posix(), path
    root = scores or directory.parent / "scores"
    for path in files(root / batch):
        yield "scores/" + path.relative_to(root).as_posix(), path


# Never carry upstream revision metadata into the portable copy.
METADATA = re.compile(r"(?:^|[_-])(?:git_)?(?:commit|sha(?:1|224|256|384|512)?|md5|hash|digest|fingerprint|checksum)(?:$|[_-])", re.I)
REVISION = re.compile(r"(?<![a-zA-Z0-9])(?:sha256:)?[a-fA-F0-9]{40,}(?![a-zA-Z0-9])")


def portable(value):
    if isinstance(value, dict):
        return {k: portable(v) for k, v in value.items() if not METADATA.search(k)}
    if isinstance(value, list):
        return [portable(x) for x in value]
    if isinstance(value, str):
        if value.lstrip().startswith(("{", "[")) and METADATA_IN_TEXT.search(value):
            try:
                return json.dumps(portable(json.loads(value)), ensure_ascii=False, separators=(",", ":"))
            except ValueError:
                pass
        return REVISION.sub("[removed]", value)
    return value


METADATA_IN_TEXT = re.compile(r"(?:commit|sha\d|md5|hash|digest|fingerprint|checksum)", re.I)


def payload(file):
    if file.suffix == ".png":
        return file.read_bytes()
    raw = file.read_text(encoding="utf-8")
    records = raw.splitlines() if file.suffix == ".jsonl" else [raw]
    return "\n".join(
        json.dumps(portable(json.loads(s)), ensure_ascii=False, separators=(",", ":"))
        for s in records if s.strip()
    ).encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description="将 v7 批次与可用评分嵌入私有离线查看器")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scores", type=Path, help="scores 根目录，默认查找批次旁的 scores")
    parser.add_argument("-o", "--output", type=Path, default=Path("runtime-report.html"))
    args = parser.parse_args()
    if args.output.exists() or args.output.suffix.lower() != ".html":
        parser.error("请指定未占用的 .html 路径")
    try:
        entries = list(collect(args.directory.resolve(), args.scores.resolve() if args.scores else None))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    template = Path(__file__).with_name("RuntimeViewer.html").read_text(encoding="utf-8")
    start, end = template.split("<!--ARCHIVE-->")
    with args.output.open("x", encoding="utf-8") as out:
        out.write(start + "[")
        for i, (key, file) in enumerate(entries):
            if i:
                out.write(",")
            content = payload(file)
            data = [key, base64.b64encode(content).decode("ascii")]
            out.write(json.dumps(data).replace("<", r"\u003c"))
        out.write("]" + end)
    print(args.output.resolve())


if __name__ == "__main__":
    main()
