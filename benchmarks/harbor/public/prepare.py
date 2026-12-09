"""Build offline graders for the two pinned Terminal-Bench 2 candidates."""

import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tomllib


REVISION = "2fd12b88aafdd04a52c298e3940bcb189f9766d6"
TASKS = {
    "log-summary-date-ranges": (
        "cbeb6ba905c2fec294f16cd5e16e3ea7f2e04d38ac2484d51a11de262aa7dc51",
        ["/app/summary.csv"],
    ),
    "multi-source-data-merger": (
        "8b32782078ff7383a1b4e5d3cecca8ce287e30f50bb4c0e5db009a18064e666e",
        ["/app/merged_users.parquet", "/app/conflicts.json"],
    ),
}


def sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def image_details(image: str) -> dict:
    output = subprocess.check_output(("docker", "image", "inspect", image))
    record, = json.loads(output)
    return record


def with_verifier(path: Path, image: str, artifacts: list[str]) -> None:
    original = path.read_text(encoding="utf-8")
    config = tomllib.loads(original)
    if config.get("artifacts") != [] or set(config["verifier"]) != {"timeout_sec", "env"}:
        raise ValueError(f"Unexpected upstream layout for {path.parent.name}")
    updated = original.replace("artifacts = []", f"artifacts = {json.dumps(artifacts)}", 1)
    updated += f'\n[verifier.environment]\ndocker_image = "{image}"\ncpus = 1\nmemory_mb = 2048\n'
    result = tomllib.loads(updated)
    if result["artifacts"] != artifacts:
        raise ValueError(f"Failed to declare artifact paths in {path}")
    path.write_text(updated, encoding="utf-8")
    (path.parent / "tests" / "docker-compose.yaml").write_text(
        "services:\n  main:\n    network_mode: none\n", encoding="utf-8",
    )


def prepare(source: Path, output: Path) -> dict:
    assets = Path(__file__).resolve().parent
    workload_images = {}
    for task, (digest, _) in TASKS.items():
        repo = f"alexgshaw/{task}"
        image = f"{repo}:20251031"
        record = image_details(image)
        if f"{repo}@sha256:{digest}" not in record["RepoDigests"] or record["Architecture"] != "amd64":
            raise ValueError(f"Unexpected registry digest or architecture for {image}")
        workload_images[task] = image
    base = workload_images["log-summary-date-ranges"]
    archive = subprocess.check_output(("git", "-C", str(source), "archive", REVISION, *TASKS))

    output.mkdir(parents=True, exist_ok=False)
    (output / "source.tar").write_bytes(archive)
    tasks = output / "tasks"
    with tarfile.open(fileobj=BytesIO(archive), mode="r:") as source_tar:
        source_tar.extractall(tasks, filter="data")

    context = output / "verifier"
    context.mkdir()
    build_files = ("Dockerfile", "test.sh", "verifier.lock")
    for name in build_files:
        shutil.copyfile(assets / name, context / name)
    for task in TASKS:
        target = context / task
        target.mkdir()
        shutil.copyfile(tasks / task / "tests" / "test_outputs.py", target / "test_outputs.py")

    with (output / "wheel-download.log").open("wb") as log:
        subprocess.run((
            "docker", "run", "--rm", "--mount", f"type=bind,source={context},target=/build",
            base, "python3", "-m", "pip", "download", "--disable-pip-version-check", "--only-binary=:all:",
            "--require-hashes", "--dest", "/build/wheels", "-r", "/build/verifier.lock",
        ), stdout=log, stderr=subprocess.STDOUT, check=True)

    manifest = {
        "source_revision": REVISION, "source_archive_sha256": sha256(archive),
        "verifier_python": "3.13.7", "verifier_base": base,
        "verifier_lock_sha256": sha256((context / "verifier.lock").read_bytes()),
        "wheel_sha256": {wheel.name: sha256(wheel.read_bytes()) for wheel in sorted((context / "wheels").glob("*.whl"))},
        "tasks": {},
    }
    for task, (digest, artifacts) in TASKS.items():
        test = context / task / "test_outputs.py"
        fingerprint = {
            "revision": REVISION, "base_digest": TASKS["log-summary-date-ranges"][0],
            "test_sha256": sha256(test.read_bytes()),
            **{name: sha256((context / name).read_bytes()) for name in build_files},
        }
        tag = sha256(json.dumps(fingerprint, sort_keys=True).encode("utf-8"))[:16]
        image = f"agent-runtime-toolkits/tbench-verifier-{task}:{tag}"
        with (output / f"{task}.build.log").open("wb") as log:
            subprocess.run((
                "docker", "build", "--pull=false", "--network=none",
                "--build-arg", f"verifier_base={base}", "--build-arg", f"task_name={task}",
                "--tag", image, str(context),
            ), stdout=log, stderr=subprocess.STDOUT, check=True)
        with_verifier(tasks / task / "task.toml", image, artifacts)
        manifest["tasks"][task] = {
            "workload_image": workload_images[task], "workload_digest": f"sha256:{digest}",
            "verifier_image": image, "verifier_image_id": image_details(image)["Id"],
            "test_outputs_sha256": sha256(test.read_bytes()), "artifacts": artifacts,
        }
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Terminal-Bench 2 repository")
    parser.add_argument("--out", type=Path, required=True, help="New directory for prepared tasks and evidence")
    args = parser.parse_args()
    output = args.out.resolve()
    manifest = prepare(args.source.resolve(), output)
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(output / "manifest.json")


if __name__ == "__main__":
    main()
