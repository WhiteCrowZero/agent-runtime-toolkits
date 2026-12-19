"""Execute one resolved attempt. SDK and benchmark code live in their adapters."""
import os
import signal
import subprocess
import time
import warnings
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryFile
from uuid import uuid4

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.collectors.boundaries import Recorder
from agent_runtime_toolkits.collectors.environment import discover
from agent_runtime_toolkits.collectors.harness_session import HarnessSession
from agent_runtime_toolkits.collectors.scope import ResourceScope
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.base import COLLECTION_READY_FILE
from agent_runtime_toolkits.harnesses.docker_task import environment_request
from agent_runtime_toolkits.harnesses.model import load_model
from agent_runtime_toolkits.replay.chat import ChatSession
from agent_runtime_toolkits.runtimes.docker import (
    DockerError,
    docker_info,
    local_image,
)
from agent_runtime_toolkits.runtimes.start_watch import StartWatch
from agent_runtime_toolkits.tasks import Task


def _terminate(process):
    """Stop the whole session started here, including SDK subprocesses."""
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        except ProcessLookupError:
            process.wait()


class Attempt:
    def __init__(self, task: Task, root: Path, workspace: Path | None, harness_path: Path | None, batch: dict | None,
                 chat: ChatSession | None = None, *, tools=None):
        self.runner_cpu_start = time.process_time_ns()
        self.chat = chat or ChatSession()
        if self.chat.mode == "replay" or tools:
            task = replace(task, config=replace(task.config, allow_internet=False))
        self.task = task
        config = self.config = task.config
        self.replay_status = "not_applicable"
        self.tools = tools
        self.model, self.secret = (None, "") if tools else load_model(
            config.project_root / ".env", offline=self.chat.mode == "replay")
        self.adapter = tools or get_adapter(config.harness_id)
        self.source = self.adapter.inspect_source(harness_path.resolve() if harness_path else config.source_path)
        if batch and "planned_cell" in batch:
            batch = dict(batch)
            cell = batch.pop("planned_cell")
            if asdict(self.model) != cell["model"] or self.source.version != cell["harness_version"]:
                raise ConfigError("Harness or model changed since planning")
        self.batch = batch
        self.benchmark = task.save_submission is not None
        experiment = batch["experiment_id"] if batch else config.experiment_id
        name = f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:10]}"
        self.workspace = (workspace or config.workspace_root / name).resolve()
        if self.workspace == Path("/"):
            raise ConfigError("Workspace must resolve to a writable directory")
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.empty_workspace = not any(self.workspace.iterdir())
        self.instance = config.harness_id
        self.archive = RunArchive.create(root, experiment, [{"instance_id": self.instance, "harness": self.instance}],
                                         backend="docker")
        self.archive.transition("preparing")
        self.environment = environment_request(config, self.workspace, self.archive.run_id,
                                               self.adapter.task_container_role, task.container_cwd)
        self.handle = None
        self.verified_network = None
        self.anchor = self.archive.inspect()["manifest"]["clock_anchor"]["t_mono_ns"]
        self.runtime = config.project_root / ".runtime/harnesses" / self.instance / self.archive.run_id
        self.agent_config = self.runtime / ("agent-config" + self.adapter.config_suffix)
        self.ready = self.runtime / COLLECTION_READY_FILE
        self.recorder = Recorder(self.runtime / "runner.jsonl", "runner")
        self.errors = []
        self.session = HarnessSession(self.archive, self.instance, self.runtime, self.recorder,
                                      config.collection_interval_ms, self.errors, config.collection_profile,
                                      config.observe_plugin and (self.adapter.observes_model or self.adapter.observes_tools))
        self.scope = ResourceScope(config.harness_cgroup)
        self.engine = {}
        self.image = self.reader = self.process = None
        self.released_ns = self.launch_ns = None
        self.exit_code = None
        self.execution = "launch_error"
        self.submission = "not_saved"
        self.validation = "not_run"
        self.native = f"instances/{self.instance}/native"

    def redact(self, data: bytes) -> bytes:
        if self.chat.token:
            data = data.replace(self.chat.token.encode(), b"[REDACTED]")
        return data.replace(self.secret.encode(), b"[REDACTED]") if self.secret else data

    def prepare(self):
        config = self.config
        self.runtime.mkdir(mode=0o700, parents=True)
        (self.runtime / "global").mkdir()
        self.session.control.mkdir(parents=True)
        if self.adapter.observes_tools and self.session.sources.plugin:
            (self.session.snapshots / "pending").mkdir(parents=True)
        inputs = dict(self.task.inputs)
        if not inputs.get("instruction_source") and not self.tools:
            inputs["task"] = self.redact(self.task.instruction.encode()).decode()
        self.archive.write_json("inputs.json", inputs)
        for name, data in self.task.files.items():
            self.archive.write_bytes(f"task/{name}", data)
        rel = None
        try:
            rendered = self.adapter.render_config(self.chat.bind(self.model), workspace=self.workspace, runtime_dir=self.runtime,
                                                  run_id=self.archive.run_id, config=config,
                                                  container_cwd=self.task.container_cwd)
            self.agent_config.write_text(rendered, encoding="utf-8")
            rel = f"{self.native}/agent-config.resolved{self.adapter.config_suffix}"
            self.archive.write_bytes(rel, self.redact(rendered.encode()))
        finally:
            self.archive.write_json("config.resolved.json", {
                "schema_version": 1, "experiment_id": self.archive.experiment_id, "harness_id": self.instance,
                **({"batch": self.batch} if self.batch else {}),
                "harness_source": {"path": str(self.source.path), "version": self.source.version},
                "agent_config": rel, **config.runtime_policy,
                "model_session": self.chat.metadata if not self.tools else None,
                "tool_source": self.tools.source.reference if self.tools else None,
                "capabilities": {"environment": sorted(self.adapter.capabilities),
                                 "observes_model": self.adapter.observes_model,
                                 "observes_tools": self.adapter.observes_tools,
                                 "initial_state": "image" if self.benchmark else
                                     "empty_workspace" if self.empty_workspace else "external_workspace"},
                "observe_plugin": self.session.sources.plugin,
                "collection_profile": config.collection_profile,
                "collection_interval_ms": config.collection_interval_ms,
                "model_name": self.model.name if self.model else None,
                "model": asdict(self.model) if self.model else None, "resources": asdict(config.resources),
                "resource_scope": "task_container", "budget_sources": ({k: "source_run" for k in self.task.budget_sources} if self.tools else self.task.budget_sources),
                "streaming": self.adapter.streaming, "environment_image": config.environment_image,
                "workspace": None if self.task.container_cwd else str(self.workspace), "smoke": self.task.smoke,
                **({"container_cwd": self.task.container_cwd} if self.benchmark else {}),
            })
        # Preserve the historical external run_wall_ns boundary for successful preparation.
        self.started_ns = time.monotonic_ns()
        with self.recorder.span("docker_info"):
            self.engine = docker_info()
        self.archive.bind_daemon(self.engine["daemon_id"])
        if self.engine["cgroup_version"] != "2":
            raise DockerError("Harness runs require Docker cgroup v2")
        self.image = local_image(config.environment_image)
        self.reader = local_image("python:3.12-slim") if self.benchmark or self.tools else self.image

        self.chat.start(self.archive, self.model, self.secret, self.task, self.source, self.image)

    def launch(self, stdout, stderr):
        base = {"PATH": os.environ.get("PATH", ""), "LANG": os.environ.get("LANG", "C.UTF-8"),
                "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8")}
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
            if name in os.environ:
                base[name] = os.environ[name]
        env = self.adapter.build_environment(base_env=base, runtime_dir=self.runtime, config_path=self.agent_config,
                                             model_name=self.model.name if self.model else None, api_key=self.chat.token or self.secret)
        if self.chat.token:
            env.update(NO_PROXY="127.0.0.1", no_proxy="127.0.0.1", MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="1")
            if self.instance == "openhands":
                env["ART_OPENHANDS_TAPE"] = self.chat.reference or self.archive.reference
        if self.session.sources.plugin:
            env.update(ART_BOUNDARIES=str(self.runtime / "observer.jsonl"), ART_TOOL_SNAPSHOTS=str(self.session.snapshots))
            if self.instance in ("pi", "openhands"):
                # Give a busy reader at least one normal sample interval to respond.
                env["ART_SNAPSHOT_WAIT_MS"] = str(max(100, self.config.collection_interval_ms))
        command = self.adapter.build_command(self.source, task=self.task.instruction, model=self.model.name if self.model else None,
                                             config_path=self.agent_config, cost_limit=self.config.model_cost_limit)
        command = self.scope.wrap(command)
        with self.recorder.span("launch"):
            self.process = subprocess.Popen(command, cwd=self.source.path, env=env, stdout=stdout, stderr=stderr,
                                            start_new_session=True)
            self.launch_ns = time.monotonic_ns()
            self.scope.await_join(self.process)
        self.session.start_host(self.process.pid, self.scope.folder)

    def try_release(self, since, deadline):
        self.handle = self.environment.acquire()
        if self.handle is None:
            return
        if self.instance in ("pi", "openhands"):
            self.verified_network = self.handle.verify_network()
        self.scope.verify(self.process.pid)
        self.session.attach(self.reader, self.handle.container, self.handle.pid, since,
                            self.config.task_timeout_s, self.environment.resources)
        self.handle.verify()
        if self.process.poll() is not None:
            raise DockerError("Harness exited before release")
        if time.monotonic() >= deadline:
            raise TimeoutError("Deadline expired before release")
        self.archive.transition("running")
        with self.recorder.span("release"):
            self.ready.touch(exist_ok=False)
            self.released_ns = time.monotonic_ns()

    def supervise(self, stdout, stderr):
        since = int(time.time())
        with self.recorder.span("harness") as harness:
            self.launch(stdout, stderr)
            harness["pid"] = self.process.pid
            start = time.monotonic()
            deadline = start + self.config.task_timeout_s
            with StartWatch(self.environment.run_id, since, start, deadline) as watch:
                while self.process.poll() is None:
                    now = time.monotonic()
                    if now >= deadline:
                        raise TimeoutError("Harness deadline exceeded")
                    if self.released_ns is None and watch.due(now):
                        self.try_release(since, deadline)
                        if self.released_ns is not None:
                            if self.task.inputs.get("dataset") == "terminal-bench-2.1":
                                deadline = self.released_ns / 1e9 + self.config.task_timeout_s
                            watch.close()
                    time.sleep(0.05)
            self.exit_code = self.process.wait()
            if self.released_ns is None:
                raise DockerError("Harness exited without verified task release")
            self.execution = "completed" if self.exit_code == 0 else "exited_error"
            harness.update(status=self.execution, exit_code=self.exit_code)

    def export(self):
        if self.released_ns is None:
            return
        if self.benchmark:
            with self.recorder.span("save_submission"):
                self.handle.export(self.task.save_submission, self.archive)
            self.submission = "saved"
        elif self.execution == "completed":
            with self.recorder.span("validation") as check:
                self.validation = self.task.check_file(self.workspace)
                check["status"] = self.validation

    def cleanup(self):
        if self.process is None:
            return
        with self.recorder.span("container_cleanup"):
            self.environment.cleanup()

    def stop(self):
        if self.process is not None and self.exit_code is None:
            _terminate(self.process)
            self.exit_code = self.process.returncode
        self.session.sources.stop.set()
        self.finished_ns = time.monotonic_ns()
        self.end_utc_ns = time.time_ns()
        self.runner_cpu_ns = time.process_time_ns() - self.runner_cpu_start
        try:
            try:
                self.session.finish()
            finally:
                self.scope.close()
            if (self.session.oom_killed or self.scope.report.get("oom_kill")) and self.execution not in ("timeout", "cancelled"):
                self.execution = "oom_killed"
            try:
                self.export()
            except (OSError, DockerError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                self.submission = "error"
                self.errors.append(f"Could not save submission: {exc}")
        finally:
            try:
                self.cleanup()
            except DockerError as exc:
                self.errors.append(str(exc))

    def seal(self, stdout, stderr):
        archive = self.archive
        archive.transition("finalizing")
        for name, stream in (("stdout.log", stdout), ("stderr.log", stderr)):
            stream.seek(0)
            archive.write_bytes(f"{self.native}/{name}", self.redact(stream.read()))
        staging = [self.runtime / "runner.jsonl", self.runtime / "observer.jsonl", self.agent_config, self.ready]
        for name, path in self.adapter.native_artifacts(self.workspace, self.runtime).items():
            if not path.is_file() and self.execution == "completed":
                self.session.issues.append("missing_native:" + name)
            if path.is_file():
                archive.write_bytes(f"{self.native}/{name}", self.redact(path.read_bytes()))
                if path.parent == self.runtime:
                    staging.append(path)
        archive.write_json("environment.json", {**discover(), "docker": self.engine,
                           "verified_network": self.verified_network,
                           "local_image": asdict(self.image) if self.image else None,
                           **({"reader_image": asdict(self.reader) if self.reader else None} if self.benchmark else {})})
        released = self.released_ns is not None
        coverage, complete = self.session.finalize((self.secret, self.chat.token), finished_ns=self.finished_ns,
                                                   end_utc_ns=self.end_utc_ns, execution=self.execution,
                                                   expect_model=released and self.session.sources.plugin and self.adapter.observes_model)
        coverage["harness_resources"] = self.scope.report
        if self.scope.options is not None:
            report = self.scope.report
            complete = (complete and report["verified"] and "cleanup_errno" not in report
                        and "cpu.stat" in report.get("end", {}) and "memory.current" in report["end"])
        complete = complete and released
        if self.tools:
            self.replay_status = self.tools.check_result(archive.path / self.native, self.validation, self.submission)
            if self.replay_status != "matched" and self.execution in ("completed", "exited_error"):
                self.execution = "replay_failed"
                self.errors.append("Tool replay: " + self.replay_status)
        else:
            trace = coverage["trace"]
            reasons = trace.pop("_tool_replay_reasons", ["trace_unavailable"])
            if not self.session.sources.plugin:
                reasons.append("plugin_disabled")
            if not complete or self.execution != "completed":
                reasons.append("incomplete_run")
            if self.benchmark:
                if self.submission != "saved":
                    reasons.append("missing_submission")
            elif not self.empty_workspace or self.validation != "passed":
                reasons.append("external_or_unvalidated_workspace")
            trace["tool_replay"] = {"eligible": not reasons, "reasons": sorted(set(reasons))}

        warmup = bool(self.batch and self.batch["warmup"])
        eligible = (not self.tools and (self.session.sources.periodic or self.session.sources.light) and not warmup and not self.task.smoke and self.execution == "completed"
                    and self.validation == "passed" and complete)
        result = {
            "schema_version": 1, "execution_status": self.execution, "validation_status": self.validation,
            "collection_status": "complete" if complete else ("partial" if self.process else "not_started"),
            "replay_status": self.replay_status, "launched": self.process is not None, "released": released,
            "exit_code": self.exit_code, "signal": -self.exit_code if self.exit_code and self.exit_code < 0 else None,
            "flags": {"measurement_eligible": eligible, "smoke": self.task.smoke,
                      **({"warmup": warmup} if self.batch else {}), "task_oom_killed": self.session.oom_killed,
                      "harness_oom_kills": self.scope.report.get("oom_kill")},
            "runner": {"cpu_through_supervision_ns": self.runner_cpu_ns,
                       "scope": "runner_process_including_threads"},
            "timing": {"run_wall_ns": self.finished_ns - self.started_ns,
                       "start_mono_ns": self.started_ns - self.anchor,
                       "end_utc_ns": self.end_utc_ns,
                       "launch_mono_ns": self.launch_ns - self.anchor if self.launch_ns else None,
                       "release_mono_ns": self.released_ns - self.anchor if released else None,
                       "end_mono_ns": self.finished_ns - self.anchor},
            "coverage": coverage, "errors": [self.redact(error.encode()).decode() for error in self.errors],
        }
        if self.benchmark:
            result["submission_status"] = self.submission
            result["harness_exit_status"] = self.adapter.exit_status(archive.path / self.native)
        archive.write_json("result.json", result)
        artifacts = tuple(p.relative_to(archive.path).as_posix() for p in archive.path.rglob("*")
                          if p.is_file() and p != archive.path / "manifest.json")
        archive.seal(artifacts)
        if complete and self.execution == "completed" and not self.errors:
            for path in staging:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    warnings.warn(f"Retained Harness staging file {path.name}: {exc}")
        return {"reference": archive.reference, "archive": str(archive.path), "result": result}

    def run(self):
        with TemporaryFile() as stdout, TemporaryFile() as stderr:
            self.started_ns = time.monotonic_ns()
            try:
                self.prepare()
                self.supervise(stdout, stderr)
            except ArchiveError:
                raise
            except KeyboardInterrupt:
                self.execution = "cancelled"
                self.errors.append("Interrupted by caller")
            except TimeoutError as exc:
                self.execution = "timeout"
                self.errors.append(str(exc))
            except (OSError, DockerError, ConfigError, ValueError, KeyError, TypeError, RuntimeError,
                    AttributeError, subprocess.SubprocessError) as exc:
                self.execution = "exited_error" if self.released_ns else "launch_error"
                self.errors.append(str(exc))
            finally:
                try:
                    self.stop()
                finally:
                    self.replay_status = self.chat.finish(self.archive, self.execution == "completed")
            if self.replay_status in ("error", "mismatch"):
                self.errors.append("Model session: " + self.chat.failed)
                if self.execution == "completed" or (self.chat.mode == "replay" and self.execution in ("launch_error", "exited_error")):
                    self.execution = "replay_failed" if self.chat.mode == "replay" else "exited_error"
            return self.seal(stdout, stderr)


def run_task(resolved: Task, data_root: Path, *, workspace: Path | None = None,
             harness_path: Path | None = None, batch_context: dict | None = None, chat: ChatSession | None = None) -> dict:
    return Attempt(resolved, data_root, workspace, harness_path, batch_context, chat).run()
