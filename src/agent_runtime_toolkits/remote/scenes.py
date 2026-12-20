"""Freeze the operation inputs before the first lease."""

import csv
import json
import os
import subprocess
from pathlib import Path

from ..edge.runner import HERE, environment, terminate
from .plan import digest


def freeze(root, tasks):
    scenes = {}
    for workload, numbers in tasks.items():
        source = root / ("alfworld/visual" if workload == "alfworld-visual" else workload)
        if not (source / ".venv/bin/python").exists():
            raise FileNotFoundError(source)
        for n in numbers:
            check = None
            if workload == "simuhome":
                path = source / f"data/benchmark/qt1_feasible_seed_{n}.json"
                task = path.stem
            elif workload == "tau2-bench":
                path = source / "data/tau2/domains/retail/db.json"
                task = sorted(json.loads(path.read_bytes())["products"])[n - 1]
            elif workload == "assetopsbench":
                path = source / "src/couchdb/scenarios_data/shared/work_order/workorders.csv"
                with path.open() as rows:
                    check = list(csv.DictReader(rows))[n - 1]["wonum"]
                task = f"workorders.csv:{n}"
            else:
                if not os.getenv("DISPLAY"):
                    raise RuntimeError("ALFWorld visual needs DISPLAY")
                data = source.parent / "data/alfworld"
                path = sorted((data / "json_2.1.1/valid_seen").glob("*/*/game.tw-pddl"))[n - 1].with_name(
                    "traj_data.json"
                )
                task = str(path.parent.relative_to(data))
            scenes[f"{workload}/{n}"] = {
                "task": task,
                "data_sha256": digest(path.read_bytes()),
                "work_order": check,
                "source": str(source),
            }
    return scenes


class Worker:
    def __init__(self, name, index, home, scene, shader_cache=None):
        source = Path(scene["source"])
        env = environment(home)
        if name == "alfworld-visual":
            if shader_cache:
                cache = Path(shader_cache).resolve()
                cache.mkdir(parents=True, mode=0o700, exist_ok=True)
                env["MESA_SHADER_CACHE_DIR"] = str(cache)
            env.update(DISPLAY=os.environ["DISPLAY"], LIBGL_ALWAYS_SOFTWARE="1")
            if os.getenv("XAUTHORITY"):
                env["XAUTHORITY"] = os.environ["XAUTHORITY"]
            if (source.parent / "display").exists():
                env["LD_LIBRARY_PATH"] = str(source.parent / "display")
        with (home / "worker.log").open("wb") as log:
            self.process = subprocess.Popen(
                [source / ".venv/bin/python", HERE / "worker.py", name, str(index)],
                cwd=source,
                env=env,
                start_new_session=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
            )
        try:
            spec = json.loads(self.process.stdout.readline())
            if spec["task"] != scene["task"]:
                raise ValueError("Scene drift")
            (self.action,) = spec["actions"]
            self.order = scene["work_order"]
        except Exception:
            self.close()
            raise

    def call(self, action):
        if action != self.action:
            raise ValueError("Action not allowed")
        self.process.stdin.write(json.dumps(action).encode() + b"\n")
        self.process.stdin.flush()
        result = json.loads(self.process.stdout.readline())
        if self.order and str(result.get("observation", {}).get("wonum")) != self.order:
            result["ok"] = False
        return result

    def close(self):
        terminate(self.process)
