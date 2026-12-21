"""Server-only task discovery and isolated native worker lifecycle."""

from contextlib import ExitStack
import json
import threading
from pathlib import Path
import subprocess
import tempfile

from ..config import ConfigError
from ..edge.gateway import encode
from ..edge.runner import HERE, environment, terminate
from ..workloads import REGISTRY


def freeze(root, base, workloads, env):
    catalogs, scenes = {}, {}
    for name in workloads:
        adapter = REGISTRY[name]
        source = root / adapter.ROOT
        task_set = base["task_sets"][name]
        if task_set not in adapter.SETS:
            raise ConfigError(f"{name}: choose task_set from {adapter.SETS}")
        excluded = {}
        tasks = base["tasks"][name]
        wanted = None if tasks in ("all", ["all"]) else tasks
        if wanted is not None and (
            not isinstance(wanted, list) or not wanted or not all(isinstance(t, str) and t for t in wanted)
            or len(set(wanted)) != len(wanted)
        ):
            raise ConfigError(f"{name}: expected unique native task IDs")
        rows = list(adapter.catalog(source, task_set, excluded, wanted))
        if wanted is not None:
            absent = set(wanted).difference(row["task"] for row in rows)
            if absent:
                raise ConfigError(f"{name}: unknown or excluded task {sorted(absent)[0]}")
        ids = [item["task"] for item in rows]
        if not ids or len(ids) != len(set(ids)):
            raise ConfigError(f"Empty or duplicate task IDs: {name}")
        blocked = [] if (source / ".venv/bin/python").exists() else ["workload .venv"]
        if hasattr(adapter, "requirements"):
            blocked.extend(adapter.requirements(source, env))
        catalogs[name] = dict(
            task_set=task_set,
            source=str(source),
            ids=ids,
            full_catalog=wanted is None,
            excluded=excluded,
            requires=sorted(adapter.REQUIRES),
            blocked=blocked,
            entry=adapter.ENTRY,
            aggregate=hasattr(adapter, "aggregate"),
        )
        for row in rows:
            scenes[name + "/" + row["task"]] = row
    return dict(base, catalogs=catalogs, scenes=scenes)


def worker_env(home, extra):
    return dict(environment(home), PYTHON_DOTENV_DISABLED="1", **extra)


# Leave room for shutdown and archiving before the 180 s control request expires.
EXCHANGE_SECONDS = 145


class Worker:
    def __init__(self, name, home, source, context, cache, env):
        self.stack = ExitStack()
        adapter = REGISTRY[name]
        try:
            self.live_user = "user_simulator" in adapter.REQUIRES and bool(env)
            scene = context["scene"]
            extra = {}
            if hasattr(adapter, "worker_env"):
                extra.update(adapter.worker_env(source, cache))
            if hasattr(adapter, "provision"):
                extra.update(adapter.provision(self.stack, source, home))
            if "user_simulator" in adapter.REQUIRES:
                extra.update(env)
            log = self.stack.enter_context((home / "worker.log").open("wb"))
            self.process = subprocess.Popen(
                [source / ".venv/bin/python", HERE / "worker.py", name],
                cwd=source,
                env=worker_env(home, extra),
                start_new_session=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
            )
            self.stack.callback(terminate, self.process)
            watchdog = threading.Timer(context["lease_seconds"], self.expire)
            watchdog.daemon = True
            watchdog.start()
            self.stack.callback(watchdog.cancel)
            self.spec = self.exchange(op="open", context=context)
            if self.spec.get("task") != scene["task"]:
                raise ValueError(self.spec.get("error", "Scene drift"))
        except BaseException:
            self.close()
            raise

    def expire(self):
        if self.process.poll() is None:
            self.process.kill()

    def exchange(self, **body):
        # A socket timeout alone cannot bound SDK retries or a blocked pipe.
        timed_out = False

        def abort():
            nonlocal timed_out
            timed_out = True
            self.expire()

        timer = None
        if body["op"] == "open" or self.live_user:
            timer = threading.Timer(EXCHANGE_SECONDS, abort)
            timer.daemon = True
            timer.start()
        try:
            self.process.stdin.write(encode(body) + b"\n")
            self.process.stdin.flush()
            line = self.process.stdout.readline()
        finally:
            if timer:
                timer.cancel()
                timer.join()
        if timed_out:
            raise TimeoutError("Workload worker timed out during " + body["op"])
        if not line:
            raise RuntimeError("Workload worker exited during " + body["op"])
        return json.loads(line)

    def close(self):
        self.stack.close()


def offline(source, name, body, extra):
    with tempfile.TemporaryDirectory() as home:
        proc = subprocess.run(
            [source / ".venv/bin/python", HERE / "worker.py", name],
            cwd=source,
            env=worker_env(Path(home), extra),
            input=encode(body) + b"\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return json.loads(proc.stdout)
