"""Run inside the selected workload's Python, with a private control pipe."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import time
import traceback


def serial(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "item"):
        return value.item()
    raise TypeError(type(value).__name__)


def main():
    sys.path[:0] = [str(Path(__file__).resolve().parents[2]), os.getcwd(), str(Path("src").resolve())]
    channel = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    from agent_runtime_toolkits.workloads import REGISTRY
    from agent_runtime_toolkits.workloads.base import outcome
    from agent_runtime_toolkits.workloads.usage import resources

    adapter = REGISTRY[sys.argv[1]]

    def send(value):
        raw = json.dumps(value, default=serial, allow_nan=False)
        for k, v in os.environ.items():
            if k.endswith(("_PASSWORD", "_API_KEY")) and v:
                raw = raw.replace(v, "[redacted]")
        print(raw, file=channel, flush=True)

    with ExitStack() as stack:
        simulator = session = None
        for line in sys.stdin:
            body = json.loads(line)
            op = body["op"]
            start, cpu = time.monotonic_ns(), time.process_time_ns()
            try:
                if op == "open":
                    if sys.argv[1] == "alfworld-visual":
                        session = adapter.Session(body["context"], stack, simulator)
                        simulator = session.env.env
                    else:
                        session = adapter.Session(body["context"], stack)
                    send(session.spec())
                elif op == "step":
                    send(session.invoke(body["action"]))
                elif op == "finalize":
                    data = session.finalize(body["trace"])
                    if "online" in data:
                        data["online"].setdefault("resources", resources(start, cpu))
                    send(
                        dict(
                            data=data,
                            history=session.history,
                            start_ns=start,
                            end_ns=time.monotonic_ns(),
                        )
                    )
                    if simulator is None:
                        break
                    session = data = None
                elif op in ("aggregate", "evaluate"):
                    result = (
                        adapter.aggregate(body["members"])
                        if op == "aggregate"
                        else adapter.evaluate(body["data"], body["options"])
                    )
                    send(dict(result, resources=resources(start, cpu)))
                    break
                else:
                    raise ValueError("Unknown worker operation")
            except Exception as exc:
                traceback.print_exc()
                error = type(exc).__name__
                if op == "step":
                    send(dict(ok=False, fatal=error, start_ns=start, end_ns=time.monotonic_ns()))
                elif op == "finalize":
                    send(
                        dict(
                            error=error,
                            history=session.history,
                            start_ns=start,
                            end_ns=time.monotonic_ns(),
                        )
                    )
                    break
                else:
                    send(dict(outcome({}, error=error), resources=resources(start, cpu)))
                    break


if __name__ == "__main__":
    main()
