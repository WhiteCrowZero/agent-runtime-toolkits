"""Host workload backend for the production Harness session and archive."""
import json
import time
from uuid import uuid4

from agent_runtime_toolkits.archive.harness_layout import finalize_resources
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.boundaries import Recorder
from agent_runtime_toolkits.collectors.harness_session import HarnessSession
from agent_runtime_toolkits.collectors.harness_trace import collect_trace
from agent_runtime_toolkits.collectors.light import read_root
from agent_runtime_toolkits.collectors.scope import counters
from agent_runtime_toolkits.collectors.session import CollectionSession


class Capture:
    def __init__(self, output, case, name, profile, parent):
        self.archive = a = RunArchive.create(output, case, [{"instance_id": name}], backend="host")
        a.transition("preparing")
        self.path = a.path
        self.errors = []
        self.parent = parent
        self.parents = {}
        self.runner = Recorder(a.path / "runner.jsonl", "runner")
        self.session = HarnessSession(a, name, a.path, self.runner, 200, self.errors, profile, True)
        self.session.snapshots.mkdir(parents=True)
        self.resources = self.session.folder / "resources"
        self.resources.mkdir()
        self.workload = CollectionSession(a, self.session.interval_ms, profile, self.session.issues, False)
        self.observer = Recorder(a.path / "observer.jsonl", "edge_gateway")
        self.end = None
        a.write_json("environment.json", dict(backend="host", delegated=bool(parent)))
        a.transition("running")

    def snapshot(self):
        start = time.monotonic_ns()
        data = dict(t_mono_ns=start)
        for name, (pid, group) in self.parents.items():
            data[name] = counters(group) if group else read_root(pid)
        key = uuid4().hex + ".json"
        (self.session.snapshots / key).write_text(json.dumps(data), encoding="utf-8")
        return key, time.monotonic_ns() - start

    def interval(self, phase, start, end, *, turn, request, source="edge_gateway", status, **fields):
        key = uuid4().hex
        self.observer._emit(dict(event_id=key, source=source, phase=phase, start_ns=start,
                                 turn_id=turn, request_id=request, **fields))
        self.observer._emit(dict(event_id=key, end_ns=end, status=status))
        return key

    def finalize(self, result):
        session, archive = self.session, self.archive
        archive.transition("finalizing")
        config = {k: result[k] for k in ("harness", "workload", "index", "mode", "model", "budget_usd",
                                         "timeout_s", "compaction_enabled", "retries")}
        requested = {"parent": self.parent} if self.parent else None
        if result["harness"] == "dsh":
            config["dsh_profile"] = result["dsh_profile"]
        archive.write_json("config.resolved.json", dict(**config, collection_interval_ms=session.interval_ms,
                           profile=session.sources.profile, scope=result["scope"], harness_cgroup=requested,
                           workload_cgroup=requested))
        archive.write_json("inputs.json", dict(task=result.get("task"), benchmark_scored=False))
        coverage = {"harness_resources": result.get("harness_resources"),
                    "workload_resources": result.get("workload_resources")}
        if self.workload.start_ns and self.end:
            report = session.sources.report(None, {}, None, self.end, None, None, workload=self.workload)
            trace = collect_trace(archive, session.instance, self.path, (), [], session.issues,
                                  finished_ns=self.end, execution="completed" if result["ok"] else "exited_error")
            seen = report.pop("observed")
            seen["plugin"] = bool(trace["model_request_count"] and trace["context_snapshot_count"])
            report["available"] = [k for k, v in seen.items() if v]
            report["missing"] = sorted(set(report["required"]) - set(report["available"]))
            self.errors.extend(trace["issues"] + report["missing"])
            if session.sources.detailed:
                for side in ("host", "workload"):
                    if not trace[side + "_full_memory_observations"]:
                        self.errors.append(side + "_memory_unavailable")
            calls = result.get("calls", 0)
            if not calls or calls != result.get("feedback") or calls != trace["tool_snapshot_pairs"]:
                self.errors.append("tool_evidence_incomplete")
            if calls != trace["context_memory"]["linked_executions"]:
                self.errors.append("tool_context_link_incomplete")
            if not seen["plugin"] or trace["model_request_count"] != trace["context_snapshot_count"]:
                self.errors.append("request_context_incomplete")
            finalize_resources(archive, session.instance)
            coverage.update(collection=report, trace=trace)
        else:
            self.errors.append("collection_not_started")
        result.update(coverage=coverage, collection_status="incomplete" if self.errors else "complete",
                      execution_status="completed" if result["ok"] else "failed", validation_status="not_scored")
        if self.errors:
            result["ok"] = False
            result.setdefault("error", ", ".join(self.errors))
        result["collection_issues"] = self.errors
        archive.write_json("result.json", result)
        archive.seal(tuple(p.relative_to(self.path).as_posix() for p in self.path.rglob("*")
                           if p.is_file() and p != self.path / "manifest.json"))
        if result["ok"]:
            from .report import case_summary
            case_summary(archive)
        else:
            archive.verify()
