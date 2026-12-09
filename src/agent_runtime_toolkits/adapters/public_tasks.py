"""Assemble the pinned Terminal-Bench task environments with installed CLIs."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tarfile
import tomllib

from agent_runtime_toolkits.adapters.installed_agents import AGENT_IMAGE, CODEX_IMAGE, VERSIONS
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.runtimes.docker import DockerError, local_image


REVISION = "2fd12b88aafdd04a52c298e3940bcb189f9766d6"
TASKS = ("log-summary-date-ranges", "multi-source-data-merger")
FILES = ("task.toml", "instruction.md", "tests/test_outputs.py", "tests/docker-compose.yaml", "runtime.json")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def prepare_public_runtime(qualification: Path, dockerfile: Path, data_root: Path) -> dict:
    qualification = qualification.resolve()
    manifest = json.loads((qualification / "manifest.json").read_bytes())
    source = (qualification / "source.tar").read_bytes()
    if manifest.get("source_revision") != REVISION or _digest(source) != manifest.get("source_archive_sha256"):
        raise ConfigError("Expected the locked and qualified Terminal-Bench source archive")
    recipe = dockerfile.read_bytes()
    try:
        node_id, codex_id = local_image(AGENT_IMAGE).id, local_image(CODEX_IMAGE).id
        fingerprint = _digest((node_id + codex_id + _digest(recipe) + _digest(source)).encode("ascii"))[:16]
        output = data_root.resolve() / "public-runtimes" / fingerprint
        output.mkdir(parents=True, exist_ok=True)
        (output / "Dockerfile").write_bytes(recipe)
        runtime = {}
        with tarfile.open(fileobj=BytesIO(source), mode="r:") as upstream:
            for name in TASKS:
                lock = manifest["tasks"][name]
                workload = local_image(lock["workload_image"])
                grader = local_image(lock["verifier_image"])
                if (
                    not any(digest.endswith("@" + lock["workload_digest"]) for digest in workload.digests)
                    or workload.architecture != "amd64" or grader.id != lock["verifier_image_id"]
                ):
                    raise ConfigError(f"Task or grader image differs from the qualified image for {name}")
                instruction = _source_file(upstream, f"{name}/instruction.md")
                test = _source_file(upstream, f"{name}/tests/test_outputs.py")
                if _digest(test) != lock["test_outputs_sha256"]:
                    raise ConfigError(f"Verifier digest differs for {name}")
                image = f"agent-runtime-toolkits/tbench-runtime-{name}:{fingerprint}"
                prepared = qualification / "tasks" / name
                config = (prepared / "task.toml").read_text(encoding="utf-8")
                parsed = tomllib.loads(config)
                if (
                    parsed["task"]["name"] != f"terminal-bench/{name}"
                    or parsed["environment"]["docker_image"] != lock["workload_image"]
                    or parsed["verifier"]["environment"]["docker_image"] != lock["verifier_image"]
                    or parsed["artifacts"] != lock["artifacts"]
                ):
                    raise ConfigError(f"Unexpected qualified task layout for {name}")
                task = output / name
                task.mkdir(exist_ok=True)
                log = output / f"{name}.build.log"
                build = subprocess.run((
                    "docker", "build", "--pull=false", "--network=none", "--file", str(output / "Dockerfile"),
                    "--build-arg", f"node_agents={AGENT_IMAGE}", "--build-arg", f"codex_agent={CODEX_IMAGE}",
                    "--build-arg", f"benchmark_base={lock['workload_image']}", "--tag", image, str(output),
                ), capture_output=True, check=False, timeout=240)
                log.write_bytes(build.stdout + build.stderr)
                if build.returncode:
                    raise ConfigError(f"Could not build the public runtime. See {log}")
                expected_line = f'docker_image = "{lock["workload_image"]}"'
                if config.count(expected_line) != 1:
                    raise ConfigError(f"Cannot pin the workload image for {name}")
                (task / "task.toml").write_text(config.replace(expected_line, f'docker_image = "{image}"'),
                                               encoding="utf-8")
                (task / "instruction.md").write_bytes(instruction)
                (task / "tests").mkdir(exist_ok=True)
                (task / "tests" / "test_outputs.py").write_bytes(test)
                (task / "tests" / "docker-compose.yaml").write_bytes(b"services:\n  main:\n    network_mode: none\n")
                cells = {
                    "source_revision": REVISION, "source_archive_sha256": _digest(source), "task_id": name,
                    "runtime_image": image, "runtime_image_id": local_image(image).id,
                    "original_workload_image_id": workload.id, "verifier_image": lock["verifier_image"],
                    "verifier_image_id": grader.id, "test_outputs_sha256": _digest(test), "versions": VERSIONS,
                }
                (task / "runtime.json").write_text(json.dumps(cells, indent=2) + "\n", encoding="utf-8")
                runtime[name] = cells
    except (DockerError, KeyError, subprocess.TimeoutExpired) as exc:
        raise ConfigError(f"Could not prepare the pinned Terminal-Bench environments: {exc}") from exc
    return {"output": str(output), "tasks": runtime}


def _source_file(source: tarfile.TarFile, name: str) -> bytes:
    member = source.getmember(name)
    if not member.isfile():
        raise ConfigError(f"Expected a file in the Terminal-Bench archive: {name}")
    with source.extractfile(member) as stream:
        return stream.read()


def public_task_files(source: Path) -> dict[str, bytes]:
    files = {name: (source / name).read_bytes() for name in FILES}
    lock = json.loads(files["runtime.json"])
    parsed = tomllib.loads(files["task.toml"].decode("utf-8"))
    ident = lock.get("task_id")
    if (
        ident not in TASKS or lock.get("source_revision") != REVISION
        or parsed["task"]["name"] != f"terminal-bench/{ident}"
        or parsed["environment"]["docker_image"] != lock["runtime_image"]
        or parsed["verifier"]["environment"]["docker_image"] != lock["verifier_image"]
        or _digest(files["tests/test_outputs.py"]) != lock["test_outputs_sha256"]
        or files["tests/docker-compose.yaml"] != b"services:\n  main:\n    network_mode: none\n"
    ):
        raise ConfigError("Terminal-Bench task files differ from the locked runtime")
    verify_public_images(lock)
    return files


def verify_public_images(lock: dict) -> None:
    try:
        if any(local_image(lock[key]).id != lock[key + "_id"] for key in ("runtime_image", "verifier_image")):
            raise ConfigError("Terminal-Bench runtime or grader image differs from its recorded identity")
    except DockerError as exc:
        raise ConfigError(str(exc)) from exc
