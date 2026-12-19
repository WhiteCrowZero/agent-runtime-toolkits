from __future__ import annotations

import argparse
from dataclasses import asdict
from importlib.metadata import version
import json
from pathlib import Path
import socket
import subprocess
import sys

from agent_runtime_toolkits.adapters.harbor import import_harbor
from agent_runtime_toolkits.adapters.installed_agents import (
    AGENT_IMAGE, CODEX_IMAGE, VERSIONS, prepare_codex_image, prepare_installed_image, run_installed_smoke,
)
from agent_runtime_toolkits.adapters.public_tasks import prepare_public_runtime
from agent_runtime_toolkits.archive.recovery import recover
from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.batch import load_batch, run_batch
from agent_runtime_toolkits.calibration_runner import run_calibration
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.collectors.harbor_runtime import COLLECTION_INTERVALS
from agent_runtime_toolkits.collectors.probe import run_probe
from agent_runtime_toolkits.concurrency import run_concurrency
from agent_runtime_toolkits.config import ConfigError, load_config
from agent_runtime_toolkits.replay.agentsysperf import run_ollama_trial
from agent_runtime_toolkits.replay.harbor_fixture import run_fixture_trial
from agent_runtime_toolkits.replay.wiremock import run_wiremock_trial
from agent_runtime_toolkits.runner import run_smoke
from agent_runtime_toolkits.runtimes.docker import DockerError, docker_info


def _parser(*, short: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="art" if short else "agent-runtime-toolkits")
    parser.add_argument("--version", action="version", version=version("agent-runtime-toolkits"))
    parser.add_argument("--data-root", type=Path, default=Path("runs"))
    commands = parser.add_subparsers(dest="command", required=True)
    from agent_runtime_toolkits.edge.runner import add_cli
    add_cli(commands)
    summary = commands.add_parser("edge-report", help="Verify edge archives and summarize collection coverage")
    summary.add_argument("paths", type=Path, nargs="+")
    summary.add_argument("--require-grid", action="store_true")
    summary.add_argument("--require-all", action="store_true", help="Require the full registered Harness x Workload grid")
    summary.add_argument("--require-cgroup", action="store_true", help="Require isolated cgroup v2 counters on both sides")
    summary.add_argument("--details", action="store_true")

    tools = commands.add_parser("replay-tools", help="Execute a trusted trace in a fresh offline Docker task without a model or SDK")
    tools.add_argument("reference", help="Verified run reference containing recorded commands")
    doctor = commands.add_parser("doctor", help="Report capabilities and optionally verify Docker limits")
    doctor.add_argument("--probe", action="store_true", help="Run an isolated Docker limits probe")
    doctor.add_argument("--image", default="python:3.12-slim", help="Probe image already present locally")
    doctor.add_argument("--format", choices=("text", "json"), default="text")
    run = commands.add_parser("calibrate" if short else "run", help="Execute a configured local calibration workload")
    run.set_defaults(command="run")
    run.add_argument("path", type=Path)
    run.add_argument("--benchmark-root", type=Path, default=Path("benchmarks"))
    run.add_argument("--image", default="python:3.12-slim", help="Execution image already present locally")
    batch = commands.add_parser("run" if short else "batch", aliases=["batch"] if short else [],
                                help="Plan or run a calibration, offline replay or Harness task matrix")
    batch.set_defaults(command="batch")
    batch.add_argument("path", type=Path)
    batch.add_argument("--plan", action="store_true")
    batch.add_argument("--benchmark-root", type=Path, default=Path("benchmarks"))
    batch.add_argument("--image", default="python:3.12-slim")
    concurrent = commands.add_parser("harbor-async", help="Run sealed Harbor recordings alone and concurrently")
    concurrent.add_argument("recordings", nargs="+", help="Passing WireMock recording references")
    concurrent.add_argument("--repetitions", type=int, default=2)
    config = commands.add_parser("check-config", help="Validate a local scaffold configuration")
    config.add_argument("path", type=Path)
    commands.add_parser("smoke", help="Exercise an unmetered local archive round trip")
    harness = commands.add_parser("harness", help="Run an external Harness through the shared experiment lifecycle")
    harness_commands = harness.add_subparsers(dest="harness_command", required=True)
    harness_check = harness_commands.add_parser("check-config", help="Validate a Harness experiment configuration")
    harness_check.add_argument("path", type=Path)
    harness_run = harness_commands.add_parser("run", help="Run one configured Harness task")
    harness_run.add_argument("path", type=Path)
    for subcommand in (harness_check, harness_run):
        subcommand.add_argument("--task-id", help="Select an instance in the configured dataset")
        subcommand.add_argument("--task-config", type=Path, help="Run a pinned benchmark task instead of smoke")
    mode = harness_run.add_mutually_exclusive_group()
    mode.add_argument("--record", action="store_true", help="Record Chat Completions responses for public inputs")
    mode.add_argument("--replay", metavar="REFERENCE", help="Only replay this sealed Harness recording")
    harness_run.add_argument("--timing", choices=("immediate", "recorded"), default="immediate")
    harness_run.add_argument("--profile", choices=("off", "light", "basic", "standard", "diagnostic"))
    harness_run.add_argument("--interval-ms", type=int)
    harness_run.add_argument("--task", help="Override the configured smoke task")
    harness_run.add_argument("--workspace", type=Path, help="Use this task workspace directory")
    harness_run.add_argument("--harness-path", type=Path, help="Override the external Harness checkout path")
    harness_run.add_argument("--expect-file", help="Expected relative output file")
    harness_run.add_argument("--expect-content", help="Exact expected UTF-8 file content")
    inspect = commands.add_parser("inspect", help="Read an existing run")
    inspect.add_argument("reference")
    inspect.add_argument("--format", choices=("text", "json"), default="text")
    harbor = commands.add_parser("import-harbor", help="Import metadata and ATIF from a Harbor trial")
    harbor.add_argument("trial_dir", type=Path)
    harbor.add_argument("--experiment-id", default="harbor-smoke")
    harbor.add_argument("--provider-usage", type=Path, help="Provider telemetry for this trial only")
    fixture = commands.add_parser("harbor-fixture", help="Run the fixed write-ok task with an offline model fixture")
    fixture.add_argument("task_dir", type=Path)
    installed_image = commands.add_parser("harbor-prepare-agents", help="Build the pinned local OpenCode and Pi image")
    installed_image.add_argument("agents_dir", type=Path, help="npm prefix with the locked installed packages")
    installed_image.add_argument("--dockerfile", type=Path, default=Path("benchmarks/harbor/installed/Dockerfile"))
    installed_image.add_argument("--image", default=AGENT_IMAGE)
    codex_image = commands.add_parser("harbor-prepare-codex", help="Build the pinned image from an installed Linux Codex binary")
    codex_image.add_argument("binary", type=Path)
    codex_image.add_argument("--dockerfile", type=Path, default=Path("benchmarks/harbor/installed/Dockerfile.codex"))
    codex_image.add_argument("--image", default=CODEX_IMAGE)
    public_runtime = commands.add_parser("harbor-prepare-public", help="Assemble the two locked Terminal-Bench runtimes")
    public_runtime.add_argument("qualification", type=Path, help="Prepared Terminal-Bench qualification directory")
    public_runtime.add_argument("--dockerfile", type=Path, default=Path("benchmarks/harbor/public/Dockerfile.runtime"))
    installed = commands.add_parser("harbor-installed-smoke", help="Run a small installed-agent task against local Ollama")
    installed.add_argument("agent", choices=VERSIONS)
    installed.add_argument("task_dir", type=Path)
    installed.add_argument("--image")
    stream_record = commands.add_parser("harbor-stream-record", help="Record an installed-agent Ollama task with WireMock")
    stream_record.add_argument("agent", choices=VERSIONS)
    stream_record.add_argument("task_dir", type=Path)
    stream_record.add_argument("--image")
    stream_replay = commands.add_parser("harbor-stream-replay", help="Replay a sealed WireMock recording on an isolated bridge")
    stream_replay.add_argument("reference")
    stream_replay.add_argument("--cpu-millis", type=int, help="Override the workload container CPU quota in millicores")
    stream_replay.add_argument("--collection-profile", choices=COLLECTION_INTERVALS, default="basic")
    stream_replay.add_argument("--change-input", action="store_true", help="Change the output file name as a negative control")
    record = commands.add_parser("harbor-record", help="Record one local Terminus-2 trial against Ollama")
    record.add_argument("task_dir", type=Path)
    record.add_argument("--agentsysperf", type=Path, required=True, help="Pinned AgentSysPerf source checkout")
    replay = commands.add_parser("harbor-replay", help="Replay a recorded Terminus-2 trial in an offline namespace")
    replay.add_argument("reference")
    replay.add_argument("--agentsysperf", type=Path, required=True)
    replay.add_argument("--task-dir", type=Path, help="Use a different task snapshot to test a replay mismatch")
    verify = commands.add_parser("verify", help="Verify a sealed run archive")
    verify.add_argument("reference")
    recovery = commands.add_parser("recover", help="Inspect or seal interrupted local runs")
    mode = recovery.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview pending recovery (default)")
    mode.add_argument("--apply", action="store_true", help="Seal archives whose owners are no longer active")
    return parser


def _print_json(document: dict[str, object]) -> None:
    print(json.dumps(document, indent=2))


def main(argv: list[str] | None = None, *, short: bool = False) -> int:
    args = _parser(short=short).parse_args(argv)
    try:
        if args.command == "edge":
            from agent_runtime_toolkits.edge import runner
            return runner.main(args)
        if args.command == "edge-report":
            from agent_runtime_toolkits.edge.report import check
            report = check(args.paths, args.require_grid, require_all=args.require_all,
                           require_cgroup=args.require_cgroup)
            if not args.details:
                report.pop("cases")
            _print_json(report)
            return 0 if report["ok"] else 1
        if args.command == "harness" and args.harness_command == "check-config":
            from agent_runtime_toolkits.harnesses.config import load_harness_config
            from agent_runtime_toolkits.harnesses import get_adapter
            from agent_runtime_toolkits.harnesses.model import load_model
            from agent_runtime_toolkits.tasks import resolve_task
            resolved = resolve_task(load_harness_config(args.path), task_config=args.task_config, task_id=args.task_id)
            config = resolved.config
            model, _ = load_model(config.project_root / ".env")
            _print_json({"experiment_id": config.experiment_id, "harness_id": config.harness_id,
                         "source_path": str(config.source_path), "agent_config": None,
                         "workspace_root": str(config.workspace_root), "model": asdict(model),
                         **config.runtime_policy, "streaming": get_adapter(config.harness_id).streaming,
                         "resources": asdict(config.resources), "environment_image": config.environment_image,
                         **({"task": resolved.inputs} if args.task_config else {})})
        elif args.command == "replay-tools":
            from agent_runtime_toolkits.replay.tools import replay_tools
            outcome = replay_tools(args.data_root, args.reference)
            _print_json(outcome)
            result = outcome["result"]
            return 0 if (result["execution_status"] == "completed" and result["replay_status"] == "matched"
                         and result["collection_status"] == "complete" and not result["errors"]) else 1
        elif args.command == "harness":
            if sys.platform != "linux":
                raise ConfigError("Run external Harnesses in Linux or WSL2")
            from agent_runtime_toolkits.harness_runner import run_harness
            outcome = run_harness(args.path, args.data_root, task=args.task, workspace=args.workspace,
                                  harness_path=args.harness_path, expected_file=args.expect_file,
                                  expected_content=args.expect_content, task_config=args.task_config, task_id=args.task_id,
                                  model_mode="record" if args.record else "replay" if args.replay else "online",
                                  recording=args.replay, timing=args.timing, profile=args.profile, interval_ms=args.interval_ms)
            _print_json(outcome)
            result = outcome["result"]
            if args.task_config:
                return 0 if result["execution_status"] == "completed" and result["submission_status"] == "saved" else 1
            return 0 if result["execution_status"] == "completed" and result["validation_status"] in ("passed", "not_configured") else 1
        elif args.command == "recover":
            _print_json({"apply": args.apply, "runs": recover(args.data_root, apply=args.apply)})
        elif args.command == "doctor" and args.probe:
            info = run_probe(args.data_root, args.image)
            if args.format == "json":
                _print_json(info)
            else:
                print(f"{info['reference']} | {info['result']['validation_status']}")
                for error in info["result"]["errors"]:
                    print(error, file=sys.stderr)
            return 0 if info["result"]["validation_status"] == "passed" else 3
        elif args.command == "doctor":
            environment = discover()
            if environment["capabilities"]["docker_cli_present"]:
                try:
                    environment["docker"] = docker_info()
                    environment["capabilities"]["docker_daemon"] = "available"
                except DockerError as exc:
                    environment["capabilities"]["docker_daemon"] = "unavailable"
                    environment["docker_error"] = str(exc)
            if args.format == "json":
                _print_json(environment)
            else:
                print(f"{environment['system']} {environment['architecture']} | Python {environment['python']}")
                print("Passive checks")
                for name, status in environment["capabilities"].items():
                    print(f"  {name}: {status}")
        elif args.command == "harbor-async":
            result, code = run_concurrency(args.data_root, args.recordings, args.repetitions)
            _print_json(result)
            return code
        elif args.command == "batch":
            batch = load_batch(args.path, args.data_root)
            if args.plan:
                _print_json(batch.plan)
            else:
                outcome, code = run_batch(batch, args.data_root, args.benchmark_root, args.image)
                _print_json(outcome)
                return code
        elif args.command == "run":
            outcome = run_calibration(load_config(args.path), args.data_root, args.benchmark_root, args.image)
            _print_json(outcome)
            result = outcome["result"]
            if result["validation_status"] == "passed" and not result["errors"]:
                return 0
            return 3 if result["execution_status"] in ("not_started", "launch_error") else 1
        elif args.command == "check-config":
            _print_json(load_config(args.path).to_dict())
        elif args.command == "harbor-prepare-agents":
            _print_json(prepare_installed_image(args.agents_dir, args.dockerfile, args.data_root, args.image))
        elif args.command == "harbor-prepare-codex":
            _print_json(prepare_codex_image(args.binary, args.dockerfile, args.data_root, args.image))
        elif args.command == "harbor-prepare-public":
            _print_json(prepare_public_runtime(args.qualification, args.dockerfile, args.data_root))
        elif args.command == "harbor-installed-smoke":
            image = args.image or (CODEX_IMAGE if args.agent == "codex" else AGENT_IMAGE)
            outcome = run_installed_smoke(args.agent, args.task_dir, args.data_root, image)
            _print_json(outcome)
            result = outcome["result"]
            return 0 if (
                outcome["harbor_exit_code"] == 0 and result["execution_status"] == "completed"
                and result["validation_status"] == "passed" and result["summary"]["tool_calls"] > 0
            ) else 1
        elif args.command in ("harbor-stream-record", "harbor-stream-replay"):
            if sys.platform != "linux":
                raise ConfigError("Run Harbor recording and replay in Linux or WSL2")
            if args.command == "harbor-stream-record":
                outcome = run_wiremock_trial(args.data_root, args.image, agent=args.agent, task=args.task_dir)
            else:
                outcome = run_wiremock_trial(
                    args.data_root, recording=args.reference, change_input=args.change_input, cpu_millis=args.cpu_millis,
                    collection_profile=args.collection_profile,
                )
            _print_json(outcome)
            result = outcome["result"]
            return 0 if (
                outcome["harbor_exit_code"] == 0 and result["execution_status"] == "completed"
                and result["validation_status"] == "passed" and result["replay_status"] in ("recorded", "matched")
                and result["flags"].get("cpu_quota_verified", True)
            ) else 1
        elif args.command in ("harbor-record", "harbor-replay"):
            if sys.platform != "linux":
                raise ConfigError("Run Harbor recording and replay in Linux or WSL2")
            is_replay = args.command == "harbor-replay"
            if is_replay and [name for _, name in socket.if_nameindex()] != ["lo"]:
                invocation = argv if argv is not None else sys.argv[1:]
                try:
                    return subprocess.run(
                        ("unshare", "--user", "--map-root-user", "--net", "sh", "-c",
                         'ip link set lo up && exec "$@"', "sh", sys.executable, "-m", "agent_runtime_toolkits", *invocation),
                        check=False,
                    ).returncode
                except FileNotFoundError as exc:
                    raise ConfigError("Replay needs Linux unshare and ip") from exc
            outcome = run_ollama_trial(
                args.agentsysperf, args.data_root, args.task_dir, record=args.reference if is_replay else None,
            )
            _print_json(outcome)
            result = outcome["result"]
            return 0 if (
                outcome["harbor_exit_code"] == 0 and result["execution_status"] == "completed"
                and result["validation_status"] == "passed" and result["replay_status"] in ("recorded", "matched")
            ) else 1
        elif args.command == "harbor-fixture":
            outcome = run_fixture_trial(args.task_dir, args.data_root)
            _print_json(outcome)
            result = outcome["result"]
            return 0 if (
                outcome["harbor_exit_code"] == 0 and result["execution_status"] == "completed"
                and result["validation_status"] == "passed" and result["replay_status"] == "matched"
            ) else 1
        elif args.command == "import-harbor":
            _print_json(import_harbor(
                args.trial_dir, args.data_root, experiment_id=args.experiment_id, provider_usage=args.provider_usage,
            ))
        elif args.command == "smoke":
            outcome = run_smoke(args.data_root)
            _print_json(outcome)
            return 0 if outcome["result"]["validation_status"] == "passed" else 1
        else:
            archive = RunArchive.open(args.data_root, args.reference)
            if args.command == "verify":
                print(f"Verified {archive.verify()} files for {archive.reference}")
            else:
                details = archive.inspect()
                if args.format == "json":
                    _print_json(details)
                else:
                    print(f"{archive.reference} | {details['manifest']['lifecycle']}")
                    if details["result"] is not None:
                        result = details["result"]
                        print(f"{result['execution_status']} | task={result['validation_status']}")
        return 0
    except ConfigError as exc:
        print(f"Configuration: {exc}", file=sys.stderr)
        return 2
    except (ArchiveError, OSError, UnicodeError) as exc:
        print(f"Archive: {exc}", file=sys.stderr)
        return 4


def art_main() -> int:
    """Short experiment CLI. Leave the legacy calibration run command intact."""
    return main(short=True)
