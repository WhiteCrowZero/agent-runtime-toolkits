"""Prepare the first 20 local TerminalWorld tasks. Docker runs only with --build."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[2] / "workloads/terminalworld"
# Fixed order for reproducibility. Keep build contexts separate from tests and solutions.
TASKS = (
    "tw_494670", "tw_474864", "tw_570064", "tw_117921", "tw_532765",
    "tw_7829", "tw_296822", "tw_17407", "tw_126420", "tw_713365",
    "tw_714449", "tw_12252", "tw_252404", "tw_502937", "tw_14106",
    "tw_90030", "tw_19419", "tw_104903", "tw_343960", "tw_768161",
)


def describe(directory):
    task = tomllib.loads((directory / "task.toml").read_text(encoding="utf-8"))
    env = task["environment"]
    context = directory / "environment"
    dockerfile = (context / "Dockerfile").read_text(encoding="utf-8")
    bases = re.findall(r"^FROM\s+(\S+)", dockerfile, re.M | re.I)
    storage = env.get("storage_mb", 10240 if env.get("storage") == "10G" else None)
    if (env["memory_mb"] != 4096 or env["cpus"] != 1 or env.get("gpus", 0)
            or env.get("allow_internet") or storage is None or len(bases) != 1
            or any(context.glob("*compose*")) or any(directory.glob("*compose*"))
            or re.findall(r"^WORKDIR\s+(\S+)", dockerfile, re.M | re.I)[-1:] != ["/app"]
            or not (directory / "instruction.md").is_file() or not (directory / "tests/test.sh").is_file()):
        raise ValueError(f"{directory}: unexpected task layout or resource requirements")

    # The selected Dockerfiles only use simple local COPY instructions.
    for source in re.findall(r"^COPY\s+(\S+)", dockerfile, re.M | re.I):
        if not (context / source).is_file():
            raise ValueError(f"{directory}: missing COPY input {source}")
    digest = sha256()
    for file in sorted(context.rglob("*")):
        if file.is_symlink():
            raise ValueError(f"Unexpected build context symlink: {file}")
        if file.is_file():
            digest.update(file.relative_to(context).as_posix().encode() + b"\0")
            digest.update(str(file.stat().st_mode).encode() + b"\0")
            digest.update(sha256(file.read_bytes()).digest())
    tag = f"art-terminalworld/{directory.name}:{digest.hexdigest()[:16]}"
    return (directory.name, tag, env["cpus"], env["memory_mb"], env.get("gpus", 0),
            storage, bases[0], task["metadata"]["category"])


def write_lines(path, lines):
    staging = path.with_suffix(path.suffix + ".tmp")
    staging.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    staging.replace(path)


def prepare(root):
    rows = [describe(root / "harbor-compatible" / task) for task in TASKS]
    batch = root / "first-batch"
    batch.mkdir(exist_ok=True)
    write_lines(batch / "tasks.txt", TASKS)
    write_lines(batch / "images.txt", (row[1] for row in rows))
    write_lines(batch / "base-images.txt", dict.fromkeys(row[6] for row in rows))
    # Historical exclusions survive a successful retry of the active batch.
    write_lines(batch / "excluded-tasks.tsv", [
        "task_id\timage\treplacement_task_id\tstage\treason",
        "tw_332013\tart-terminalworld/tw_332013:2ba0106c527bca36\ttw_104903\tbuild\t"
        "npm install extra-iterable: E404 for @jsr/nodef__extra-function@^1.4.1 on registry.npmjs.org",
    ])
    write_lines(batch / "task-images.tsv", [
        "task_id\timage\tcpus\tmemory_mib\tgpus\tstorage_mib\tbase_image\tcategory",
        *("\t".join(map(str, row)) for row in rows),
    ])
    print(f"{len(rows)} tasks, 4096 MiB each: {batch}", flush=True)
    return batch, rows


def image_id(tag):
    result = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", tag],
                            capture_output=True, text=True)
    value = result.stdout.strip()
    if result.returncode == 0 and re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        return value
    return None


def build(batch, rows):
    subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], check=True)
    built = ["image\timage_id"]
    failed = []
    for index, (task, tag, *_) in enumerate(rows, 1):
        identifier = image_id(tag)
        print(f"[{index}/{len(rows)}] {'reuse' if identifier else 'build'} {tag}", flush=True)
        if not identifier:
            context = batch.parent / "harbor-compatible" / task / "environment"
            result = subprocess.run(["docker", "build", "--tag", tag, str(context)])
            if result.returncode == 0:
                identifier = image_id(tag)
        if identifier:
            built.append(f"{tag}\t{identifier}")
        else:
            failed.append(tag)
            print(f"Failed: {task}", file=sys.stderr)
        # Local image IDs are not registry digests. Never invent a repo digest.
        write_lines(batch / "built-images.tsv", built)
        write_lines(batch / "failed-images.txt", failed)
    print(f"Ready: {len(built) - 1}/{len(rows)}. Failed: {len(failed)}.")
    return int(bool(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="TerminalWorld dataset root")
    parser.add_argument("--build", action="store_true", help="build missing images serially, reusing existing tags")
    args = parser.parse_args()
    batch, rows = prepare(args.root.resolve())
    return build(batch, rows) if args.build else 0


if __name__ == "__main__":
    sys.exit(main())
