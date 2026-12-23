from __future__ import annotations

import argparse
from importlib.metadata import version
import json
from pathlib import Path
import sys

from agent_runtime_toolkits.archive.recovery import recover
from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.calibration_runner import DEFAULT_BENCHMARK_ROOT, run_calibration
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.collectors.probe import run_probe
from agent_runtime_toolkits.config import ConfigError, load_config
from agent_runtime_toolkits.edge.runner import add_cli
from agent_runtime_toolkits.runner import run_smoke
from agent_runtime_toolkits.runtimes.docker import DockerError, docker_info


def _parser(*, short: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="art" if short else "agent-runtime-toolkits")
    parser.add_argument("--version", action="version", version=version("agent-runtime-toolkits"))
    parser.add_argument("--data-root", type=Path, default=Path("runs"))
    commands = parser.add_subparsers(dest="command", required=True)
    add_cli(commands)
    serve = commands.add_parser("serve", help="Host native benchmark HTTP services")
    serve.add_argument("--config", type=Path, required=True)
    serve.add_argument("--model")
    serve.add_argument("--live", action="store_true")
    serve.add_argument("--env-file", type=Path, help="Override the project root .env file")

    evaluate = commands.add_parser("evaluate", help="Publish or replay native evaluations on the server")
    evaluate.add_argument("batch", type=Path)
    evaluate.add_argument("--scores-root", type=Path)
    evaluate.add_argument("--run-id", action="append", help="Only these run IDs (repeatable)")
    evaluate.add_argument("--workload-root", type=Path, default=Path("../workloads"))
    evaluate.add_argument("--plan-only", action="store_true")
    evaluate.add_argument("--env-file", type=Path, help="Override the project root .env file")
    evaluate.add_argument("--aggregate", action="store_true", help="Also build native group reports")
    evaluate.add_argument("--evaluation-group")
    policy = evaluate.add_mutually_exclusive_group()
    for option in ("--missing-only", "--retry-failed", "--reevaluate"):
        policy.add_argument(option, action="store_true")

    merge = commands.add_parser("merge", help="Copy active v7 runs into one new batch")
    merge.add_argument("batches", type=Path, nargs="+", help="Source batch directories in case order")
    merge.add_argument("--output", type=Path, required=True, help="Destination batch directory")
    merge.add_argument("--dry-run", action="store_true", help="Validate and preview without writing")

    overhead = commands.add_parser("edge-overhead", help="Screen archived S0/S2 pairs against the 5% limit")
    overhead.add_argument("paths", type=Path, nargs="+", help="S0 S2 [S0 S2 ...]")
    summary = commands.add_parser("edge-report", help="Verify edge archives and summarize collection coverage")
    summary.add_argument("paths", type=Path, nargs="+")
    summary.add_argument("--require-plan", action="store_true")
    summary.add_argument("--require-grid", action="store_true")
    summary.add_argument("--require-all", action="store_true", help="Require the full registered Harness x Workload grid")
    summary.add_argument("--require-cgroup", action="store_true", help="Require verified cgroup v2 counters")
    summary.add_argument("--scores-root", type=Path)
    summary.add_argument("--evaluation-group")
    summary.add_argument("--details", action="store_true", help="Show 10 cases per page, issues first")
    summary.add_argument("--page", type=int, help="Show page N of cases (implies --details)")
    summary.add_argument("--json", action="store_true", help="Use original JSON output (all pages)")
    summary.add_argument("--judge-only", action="store_true", help="List cases with LLM grading criteria")
    summary.add_argument("--sample", type=int, help="Randomly inspect N completed real Judge decisions")
    summary.add_argument("--seed", type=int, help="Reproduce a Judge sample from the same batch")

    doctor = commands.add_parser("doctor", help="Report capabilities and optionally verify Docker limits")
    doctor.add_argument("--probe", action="store_true", help="Run an isolated Docker limits probe")
    doctor.add_argument("--image", default="python:3.12-slim", help="Probe image already present locally")
    doctor.add_argument("--format", choices=("text", "json"), default="text")
    run = commands.add_parser("calibrate", help="Execute a configured local calibration workload")
    run.add_argument("path", type=Path)
    run.add_argument("--benchmark-root", type=Path, default=DEFAULT_BENCHMARK_ROOT,
                     help="Parent of calibration/ (default: bundled workload and verifier)")
    run.add_argument("--image", default="python:3.12-slim", help="Execution image already present locally")
    config = commands.add_parser("check-config", help="Validate a calibration configuration")
    config.add_argument("path", type=Path)
    commands.add_parser("smoke", help="Exercise an unmetered local archive round trip")
    inspect = commands.add_parser("inspect", help="Read an existing run")
    inspect.add_argument("reference")
    inspect.add_argument("--format", choices=("text", "json"), default="text")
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
        if args.command == "merge":
            from .remote.merge import merge
            _print_json(merge(args.batches, args.output, args.dry_run))
            return 0
        if args.command == "edge-overhead":
            from .remote.calibration import pairs
            if len(args.paths) % 2:
                raise ConfigError("Expected pairs of S0 and S2 paths")
            _print_json(pairs(args.paths))
            return 0
        if args.command == "serve":
            from .remote.server import serve
            return serve(args)
        if args.command == "edge":
            if not args.config:
                raise ConfigError("Native experiments require --config.")

            from agent_runtime_toolkits.edge import runner
            return runner.main(args, sys.argv[1:] if argv is None else argv)
        if args.command == "evaluate":
            from .remote.evaluation import evaluate
            result = evaluate(args)
            _print_json(result)
            issues = {"blocked", "failed", "unsupported"}
            return int(not args.plan_only and (bool(issues.intersection(result["statuses"]))
                       or any(r["status"] in issues for r in result["aggregates"])))
        if args.command == "edge-report":
            from .remote.evidence import report as verify_remote
            if args.sample is not None and args.sample < 1:
                raise ConfigError("--sample must be positive")
            if args.seed is not None and args.sample is None:
                raise ConfigError("--seed requires --sample")
            if len(args.paths) != 1:
                raise ConfigError("Verify one native batch at a time")
            if args.page is not None:
                if args.page < 1 or args.json:
                    raise ConfigError("--page requires a positive number and text output")
                args.details = True
            report = verify_remote(args.paths[0], args)
            if args.judge_only or args.sample is not None:
                from .remote.evidence import judge_review
                report = judge_review(report, args.paths[0], args)
            if args.json:
                if not args.details and "returned" not in report:
                    report.pop("cases")
                _print_json(report)
            else:
                from .remote.display import print_report
                print_report(report, args.details, args.page or 1)
            return 0 if report["ok"] else 1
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
        elif args.command == "calibrate":
            outcome = run_calibration(load_config(args.path), args.data_root, args.benchmark_root, args.image)
            _print_json(outcome)
            result = outcome["result"]
            if result["validation_status"] == "passed" and not result["errors"]:
                return 0
            return 3 if result["execution_status"] in ("not_started", "launch_error") else 1
        elif args.command == "check-config":
            _print_json(load_config(args.path).to_dict())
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
    except (KeyError, ValueError, TypeError) as exc:
        print(f"Invalid configuration or archive ({type(exc).__name__})", file=sys.stderr)
        return 2
    except (ArchiveError, OSError, UnicodeError) as exc:
        print(f"Archive: {exc}", file=sys.stderr)
        return 4


def art_main() -> int:
    """Short executable name for the same command set."""
    return main(short=True)
