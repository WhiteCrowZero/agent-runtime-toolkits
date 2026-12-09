"""Stage pinned installed runtimes and launch public smoke tasks with Harbor."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import tomllib
from uuid import uuid4

from agent_runtime_toolkits.adapters.harbor import HarborTrialEvidence, import_harbor
from agent_runtime_toolkits.adapters.terminus import HARBOR
from agent_runtime_toolkits.collectors.harbor_runtime import HarborObservation, run_observed_harbor
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.runtimes.docker import DockerError, Image, local_image


NODE_IMAGE = "node:22.22.3-bookworm-slim"
NODE_DIGEST = "node@sha256:e21fc383b50d5347dc7a9f1cae45b8f4e2f0d39f7ade28e4eef7d2934522b752"
AGENT_IMAGE = "agent-runtime-toolkits/t08-node:22.22.3"
CODEX_IMAGE = "agent-runtime-toolkits/codex:0.174.0"
PACKAGES = {"opencode-ai": "1.19.6", "@earendil-works/pi-coding-agent": "0.85.1"}
VERSIONS = {"opencode": PACKAGES["opencode-ai"], "pi": PACKAGES["@earendil-works/pi-coding-agent"], "codex": "0.174.0"}
MODEL = "qwen3:0.6b"
CODEX_MODEL = "qwen3:0.6b-ctx8192"
LOCAL_ENDPOINT = "http://host.docker.internal:11434/v1"
SMOKE_PROMPT = (
    "# Write one file\n\n"
    "Use the bash tool to run this command: echo OK > /workspace/result.txt && wc -c < /workspace/result.txt\n"
    "The byte count must be 3. Finish after the bash command reports 3. /no_think\n"
)
CODEX_SMOKE_PROMPT = (
    "# Write one file\n\n"
    "Use exec_command to run: echo OK > /workspace/result.txt && wc -c < /workspace/result.txt\n"
    "In the tool arguments, set sandbox_permissions to use_default. Never request escalation. "
    "The byte count must be 3. Finish after the command reports 3. /no_think\n"
)


def prepare_installed_image(agents_dir: Path, dockerfile: Path, data_root: Path, name: str) -> dict:
    lock = (agents_dir / "package-lock.json").read_bytes()
    packages = json.loads(lock)["packages"]
    for package, version in PACKAGES.items():
        if packages.get(f"node_modules/{package}", {}).get("version") != version:
            raise ConfigError(f"Expected {package}@{version} in the supplied npm lockfile")
    try:
        node = local_image(NODE_IMAGE)
        if NODE_DIGEST not in node.digests or node.architecture != "amd64":
            raise ConfigError(f"Expected the pinned linux/amd64 image: {NODE_IMAGE}")
        with TemporaryDirectory(prefix="agent-runtime-toolkits-agent-build-") as folder:
            context = Path(folder)
            shutil.copytree(agents_dir / "node_modules", context / "node_modules", symlinks=True)
            shutil.copyfile(dockerfile, context / "Dockerfile")
            build = subprocess.run(
                ("docker", "build", "--pull=false", "--network", "none", "--tag", name, str(context)),
                capture_output=True, timeout=240, check=False,
            )
            destination = data_root.resolve() / "installed-images" / uuid4().hex
            destination.mkdir(parents=True, exist_ok=False)
            (destination / "build.log").write_bytes(build.stdout + build.stderr)
            (destination / "package-lock.json").write_bytes(lock)
            shutil.copyfile(dockerfile, destination / "Dockerfile")
            if build.returncode:
                raise ConfigError(f"Docker image build failed. See {destination / 'build.log'}")
        image = local_image(name)
    except DockerError as exc:
        raise ConfigError(str(exc)) from exc
    record = {
        "image": name, "image_id": image.id, "node_image": node.id, "node_digest": NODE_DIGEST,
        "package_lock_sha256": hashlib.sha256(lock).hexdigest(),
        "versions": {agent: VERSIONS[agent] for agent in ("opencode", "pi")},
    }
    (destination / "manifest.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return {**record, "build_evidence": str(destination)}


def prepare_codex_image(binary: Path, dockerfile: Path, data_root: Path, name: str) -> dict:
    destination = data_root.resolve() / "installed-images" / uuid4().hex
    destination.mkdir(parents=True, exist_ok=False)
    try:
        node = local_image(NODE_IMAGE)
        if NODE_DIGEST not in node.digests or node.architecture != "amd64":
            raise ConfigError(f"Expected the pinned linux/amd64 image: {NODE_IMAGE}")
        with TemporaryDirectory(prefix="agent-runtime-toolkits-codex-build-") as folder:
            context = Path(folder)
            staged = context / "codex"
            shutil.copyfile(binary, staged)
            with staged.open("rb") as artifact:
                digest = hashlib.file_digest(artifact, "sha256").hexdigest()
            shutil.copyfile(dockerfile, context / "Dockerfile")
            shutil.copyfile(dockerfile, destination / "Dockerfile")
            build = subprocess.run(
                ("docker", "build", "--pull=false", "--network", "none", "--tag", name, str(context)),
                capture_output=True, timeout=240, check=False,
            )
            (destination / "build.log").write_bytes(build.stdout + build.stderr)
            if build.returncode:
                raise ConfigError(f"Codex image build failed. See {destination / 'build.log'}")
        image = resolve_installed_agent("codex", name)
    except (DockerError, subprocess.SubprocessError) as exc:
        raise ConfigError(f"Could not build the Codex runtime. See {destination}") from exc
    record = {"image": name, "image_id": image.id, "node_image": node.id, "node_digest": NODE_DIGEST,
              "codex_binary_sha256": digest, "versions": {"codex": VERSIONS["codex"]}}
    (destination / "manifest.json").write_bytes((json.dumps(record, indent=2) + "\n").encode("utf-8"))
    return {**record, "build_evidence": str(destination)}


def installed_task_files(source: Path, image: str, *, agent: str | None = None) -> dict[str, bytes]:
    config = (source / "task.toml").read_text(encoding="utf-8")
    if tomllib.loads(config)["task"]["name"] != "agent-runtime-toolkits/write-ok":
        raise ConfigError("The installed-agent smoke expects the bundled write-ok task")
    config = config.replace("artifacts = []", 'artifacts = ["/workspace/result.txt"]', 1)
    config = config.replace("timeout_sec = 30", "timeout_sec = 75", 1)
    config = config.replace("memory_mb = 256", f"docker_image = {json.dumps(image)}\nmemory_mb = 512", 1)
    resolved = tomllib.loads(config)
    if (
        resolved["environment"].get("docker_image") != image
        or resolved["agent"]["timeout_sec"] != 75
        or resolved["artifacts"] != ["/workspace/result.txt"]
    ):
        raise ConfigError("Unexpected write-ok task layout")
    return {
        "task.toml": config.encode("utf-8"),
        "instruction.md": (CODEX_SMOKE_PROMPT if agent == "codex" else SMOKE_PROMPT).encode("utf-8"),
        "environment/docker-compose.yaml": b"services:\n  main:\n    network_mode: bridge\n",
        "tests/test.sh": (source / "tests" / "test.sh").read_bytes(),
    }


def installed_model(agent: str) -> str:
    return CODEX_MODEL if agent == "codex" else MODEL


def _agent_options(agent: str, model_name: str, *, public_task: bool) -> tuple[str, tuple[str, ...]]:
    turns = 8 if public_task else 2
    if agent == "codex":
        config = {
            "model_context_window": 8192, "analytics": {"enabled": False}, "model_provider": "toolkits",
            "model_providers": {"toolkits": {"name": "Local replay", "env_key": "OPENAI_API_KEY",
                                            "wire_api": "responses", "supports_websockets": False}},
        }
        return f"openai/{model_name}", ("--ak", "reasoning_effort=none", "--ak", "config=" + json.dumps(config))
    if agent == "pi":
        return f"openai/{model_name}", (
            "--ak", "reasoning_effort=off", "--ak", f"max_turns={turns}", "--ak", "max_output_tokens=256",
            "--ak", "context_window=8192", "--ae", "PI_OFFLINE=1",
        )
    model = f"harness-ollama/{model_name}"
    overlay = {
        "small_model": model, "snapshot": False, "agent": {"build": {"steps": turns}},
        "provider": {"harness-ollama": {
            "npm": "@ai-sdk/openai-compatible", "name": "Ollama",
            "options": {"name": "harness-ollama"},
            "models": {model_name: {
                "name": "Qwen3 0.6B", "tool_call": True, "reasoning": False,
                "limit": {"context": 8192, "output": 512},
                "options": {"reasoningEffort": "none"},
            }},
        }},
    }
    if not public_task:
        overlay["permission"] = {"edit": "deny", "write": "deny"}
    return model, (
        "--ak", "opencode_config=" + json.dumps(overlay),
        "--ae", "OPENCODE_DISABLE_MODELS_FETCH=true", "--ae", "OPENCODE_DISABLE_AUTOUPDATE=true",
    )


def resolve_installed_agent(agent: str, image_name: str) -> Image:
    version = VERSIONS[agent]
    try:
        image = local_image(image_name)
        checked = subprocess.run(
            ("docker", "run", "--rm", "--network", "none", image.id, agent, "--version"),
            capture_output=True, timeout=15, check=True, encoding="utf-8",
        )
    except (DockerError, OSError, subprocess.SubprocessError) as exc:
        raise ConfigError(f"Cannot verify {agent} in the prepared image") from exc
    expected = f"codex-cli {version}" if agent == "codex" else version
    if checked.stdout.strip() != expected:
        raise ConfigError(f"Expected {agent} {version} in {image_name}")
    return image


def launch_installed_agent(
    agent: str, files: dict[str, bytes], root: Path, job: str, endpoint: str, *,
    network: str | None = None, model_name: str | None = None, cpu_millis: int | None = None,
    collection_profile: str = "basic",
) -> tuple[Path, int, HarborObservation, tuple[str, ...], dict[str, bytes]]:
    task = tomllib.loads(files["task.toml"].decode("utf-8"))
    public_task = "runtime.json" in files
    snapshot = root / "harbor-inputs" / job / task["task"]["name"].rsplit("/", 1)[-1]
    for name, content in files.items():
        path = snapshot / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    jobs = root / "harbor-native"
    model, options = _agent_options(agent, model_name or installed_model(agent), public_task=public_task)
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "UV_CACHE_DIR") if key in os.environ}
    env.update({
        "OPENAI_API_KEY": "ollama-local-only", "HARBOR_TELEMETRY": "0", "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "NO_PROXY": "127.0.0.1,localhost,host.docker.internal", "no_proxy": "127.0.0.1,localhost,host.docker.internal",
    })
    if network:
        env["AGENT_RUNTIME_TOOLKITS_NETWORK"] = network
    api_format = "openai_responses" if agent == "codex" else "openai_chat_completions"
    cpu_override = ("--override-cpus", str(cpu_millis / 1000)) if cpu_millis is not None else ()
    command = (
        *HARBOR, "harbor", "run", "-p", str(snapshot), "-o", str(jobs), "--job-name", job,
        "-a", agent, "-m", model, "--base-url", endpoint, "--api-format", api_format,
        "--api-key-name", "OPENAI_API_KEY", "--ak", "skip_install=true", "--ak", "disable_web_search=true",
        "--no-force-build", "-k", "1", "-n", "1", "-r", "0", "--quiet", *cpu_override, *options,
    )
    try:
        max_seconds = int(task["agent"]["timeout_sec"] + task["verifier"]["timeout_sec"]) + 90 if public_task else 135
        code, observation = run_observed_harbor(
            command, env, root, job, max_seconds=max_seconds, collection_profile=collection_profile,
        )
    except (DockerError, OSError, subprocess.SubprocessError) as exc:
        raise ConfigError(f"Harbor job could not finish. See harbor-observation/{job}") from exc
    trials = list((jobs / job).glob("*/result.json"))
    if len(trials) != 1:
        raise ConfigError(f"Expected one Harbor trial. See harbor-observation/{job}")
    trial = trials[0].parent
    retained = {f"task/{name}": content for name, content in files.items()}
    artifact_names = [f"artifacts/{path.lstrip('/')}" for path in task["artifacts"]]
    for name in (f"agent/{agent}.txt", "verifier/reward.txt", "verifier/test-stdout.txt", "verifier/ctrf.json", *artifact_names):
        path = trial / name
        if path.is_file():
            retained[f"harbor/{name}"] = path.read_bytes()
    if agent in ("pi", "codex"):
        for path in sorted((trial / "agent").glob("**/sessions/**/*.jsonl")):
            retained["harbor/" + path.relative_to(trial).as_posix()] = path.read_bytes()
    for name in ("stdout.log", "stderr.log"):
        retained[f"harbor/launcher/{name}"] = (observation.path / name).read_bytes()
    return trial, code, observation, options, retained


def run_installed_smoke(agent: str, task_dir: Path, data_root: Path, image_name: str) -> dict:
    root = data_root.resolve()
    image = resolve_installed_agent(agent, image_name)
    job = f"t08-{agent}-ollama-{uuid4().hex[:12]}"
    files = installed_task_files(task_dir.resolve(), image_name, agent=agent)
    trial, code, observation, options, retained = launch_installed_agent(agent, files, root, job, LOCAL_ENDPOINT)
    evidence = HarborTrialEvidence(
        config={"mode": "ollama_live_smoke", "harness": agent, "harbor_version": "0.28.0", "agent_options": list(options)},
        inputs={"agent": agent, "agent_version": VERSIONS[agent], "model": installed_model(agent),
                "resolved_image": {"id": image.id},
                "task_files_sha256": {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}},
        receipt=None, files=retained,
    )
    outcome = import_harbor(trial, root, experiment_id=f"t08-{agent}-ollama",
                            runtime=observation, replay_evidence=evidence)
    return {**outcome, "harbor_job_id": job, "harbor_exit_code": code}
