"""Server-only task discovery and isolated native worker lifecycle."""

from contextlib import ExitStack
import json
import os
import threading
import signal
from pathlib import Path
import subprocess
import tempfile

from ..config import ConfigError
from ..edge.gateway import encode
from ..edge.runner import HERE, environment, terminate
from ..workloads import REGISTRY
from .plan import IDLE_TIMEOUT_SECONDS, FINALIZE_SECONDS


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
        rows = list(adapter.catalog(source, task_set, excluded, wanted, preview=env.get("preview", False)))
        if name == "simuhome" and wanted is None:
            for row in rows:
                if row.get("split", "").startswith("qt4-"):
                    excluded[row["task"]] = "QT4 runs separately using explicit task IDs"
            rows = [row for row in rows if row["task"] not in excluded]
        if wanted is not None:
            absent = set(wanted).difference(row["task"] for row in rows)
            if absent:
                raise ConfigError(f"{name}: unknown or excluded task {sorted(absent)[0]}")
        ids = [item["task"] for item in rows]
        if not ids or len(ids) != len(set(ids)):
            raise ConfigError(f"Empty or duplicate task IDs: {name}")
        blocked = [] if (source / ".venv/bin/python").exists() else ["workload .venv"]
        if name == "simuhome" and base.get("simuhome_cluster_doc"):
            if not os.getenv("SIMUHOME_EMBEDDINGS_API_KEY", "").strip():
                blocked.append("SIMUHOME_EMBEDDINGS_API_KEY missing on server")
            index = source / "data/vector_db/matter_index"
            if not all((index / f).is_file() for f in ("index.faiss", "index.pkl")):
                blocked.append("SimuHome Matter index missing")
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
            if name == "simuhome" and base.get("simuhome_cluster_doc"):
                row["cluster_doc"] = True
            scenes[name + "/" + row["task"]] = row
    return dict(base, catalogs=catalogs, scenes=scenes)


def worker_env(home, extra):
    return dict(environment(home), PYTHON_DOTENV_DISABLED="1", **extra)


# Leave room for shutdown and archiving before the 180 s control request expires.
EXCHANGE_SECONDS = 145


class Worker:
    def __init__(self, name, home, source, context, cache):
        self.stack = ExitStack()
        adapter = REGISTRY[name]
        try:
            extra = {}
            if name == "simuhome" and context["scene"].get("cluster_doc"):
                extra["OPENAI_API_KEY"] = os.environ["SIMUHOME_EMBEDDINGS_API_KEY"]
            if hasattr(adapter, "worker_env"):
                extra.update(adapter.worker_env(source, cache))
            if hasattr(adapter, "provision"):
                extra.update(adapter.provision(self.stack, source, home))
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
            self.open(context)
        except BaseException:
            self.close()
            raise

    def open(self, context):
        self.spec = self.exchange(op="open", context=context)
        if self.spec.get("task") != context["scene"]["task"]:
            raise ValueError(self.spec.get("error", "Scene drift"))

    def expire(self):
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                self.process.kill()

    def exchange(self, **body):
        # A socket timeout alone cannot bound SDK retries or a blocked pipe.
        timed_out = False

        def abort():
            nonlocal timed_out
            timed_out = True
            self.expire()

        limit = EXCHANGE_SECONDS if body["op"] == "open" else IDLE_TIMEOUT_SECONDS
        if body["op"] == "finalize":
            limit = FINALIZE_SECONDS
        timer = threading.Timer(limit, abort)
        timer.daemon = True
        timer.start()
        try:
            self.process.stdin.write(encode(body) + b"\n")
            self.process.stdin.flush()
            line = self.process.stdout.readline()
        except OSError:
            if not timed_out:
                raise
        finally:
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
            check=True, timeout=FINALIZE_SECONDS,
        )
        return json.loads(proc.stdout)
