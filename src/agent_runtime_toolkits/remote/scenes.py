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
from ..workloads.base import files, fingerprint, sha, version


def freeze(root, base, workloads, env):
    catalogs, scenes = {}, {}
    for name in workloads:
        adapter = REGISTRY[name]
        source = root / adapter.ROOT
        task_set = base["task_sets"][name]
        if task_set not in adapter.SETS:
            raise ConfigError(f"{name}: choose task_set from {adapter.SETS}")
        excluded = {}
        rows = list(adapter.catalog(source, task_set, excluded))
        ids = [item["task"] for item in rows]
        if not ids or len(ids) != len(set(ids)):
            raise ConfigError(f"Empty or duplicate task IDs: {name}")
        blocked = [] if (source / ".venv/bin/python").exists() else ["workload .venv"]
        if hasattr(adapter, "requirements"):
            blocked.extend(adapter.requirements(source, env))
        catalogs[name] = dict(
            task_set=task_set,
            source=str(source),
            version=version(source),
            ids=ids,
            ids_sha256=sha("".join(t + "\n" for t in sorted(ids)).encode()),
            excluded=excluded,
            content_sha256=fingerprint(rows),
            requires=sorted(adapter.REQUIRES),
            blocked=blocked,
            entry=adapter.ENTRY,
            adapter_sha256=sha(Path(adapter.__file__).read_bytes()),
            aggregate=hasattr(adapter, "aggregate"),
        )
        for row in rows:
            scenes[name + "/" + row["task"]] = row
    return dict(base, catalogs=catalogs, scenes=scenes)


def worker_env(home, extra):
    return dict(environment(home), PYTHON_DOTENV_DISABLED="1", **extra)


class Worker:
    def __init__(self, name, home, source, context, cache, env):
        self.stack = ExitStack()
        adapter = REGISTRY[name]
        try:
            scene = context["scene"]
            if files(source, [source / key for key in scene["files"]]) != scene["files"]:
                raise ValueError("Frozen task changed")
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
        self.process.stdin.write(encode(body) + b"\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())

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
