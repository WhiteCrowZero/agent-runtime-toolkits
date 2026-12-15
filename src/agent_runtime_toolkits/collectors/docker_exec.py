"""Observe Docker exec lifetimes, including commands shorter than the sample interval."""

import json
import re
import subprocess
import time
from threading import Thread

from agent_runtime_toolkits.runtimes.docker import container_id


class DockerExecMonitor:
    def __init__(self, container: str, since: int):
        self.container = container_id(container)
        self._executions = {}
        self.issues = set()
        self.process = subprocess.Popen(
            ("docker", "events", "--since", str(since), "--filter", f"container={self.container}",
             "--filter", "type=container", "--filter", "event=exec_start", "--filter", "event=exec_die",
             "--format", "{{json .}}"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self.thread = Thread(target=self._consume, daemon=True)
        self.thread.start()

    def _consume(self):
        # Action and Actor may contain arbitrary command arguments. Keep only selected fields.
        start = time.thread_time_ns()
        with self.process.stdout as stream:
            for line in stream:
                try:
                    self._record(json.loads(line))
                except (ValueError, TypeError, KeyError, AttributeError):
                    self.issues.add("invalid_docker_event")

        self.cpu_ns = time.thread_time_ns() - start

    def _record(self, row):
        actor = row["Actor"]
        attrs = actor["Attributes"]
        key = attrs.get("execID", "")
        if actor["ID"] != self.container or not re.fullmatch(r"[0-9a-f]{64}", key):
            return
        stamp = int(row["timeNano"])
        event = self._executions.setdefault(key, {
            "event_id": key, "phase": "docker_exec", "source": "docker_events",
            "start_utc_ns": None, "end_utc_ns": None, "status": "incomplete",
        })
        if row["Action"].startswith("exec_start"):
            event["start_utc_ns"] = stamp
        elif row["Action"] == "exec_die":
            event["end_utc_ns"] = stamp
            if "exitCode" in attrs:
                event["returncode"] = int(attrs["exitCode"])
        if event["start_utc_ns"] is not None and event["end_utc_ns"] is not None and "returncode" in event:
            event["status"] = "ok" if event["returncode"] == 0 else "error"

    def stop(self) -> list[dict]:
        if self.process.poll() is not None:
            self.issues.add("docker_events_ended_early")
        else:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.thread.join(timeout=2)
        if self.thread.is_alive():
            self.issues.add("docker_events_incomplete")
            return []
        return list(self._executions.values())
