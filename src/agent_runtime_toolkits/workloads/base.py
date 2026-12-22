import json
import os
import time


def read(path):
    return json.loads(path.read_bytes())


def files(root, paths):
    return {os.path.relpath(p, root): p.is_file() for p in sorted(paths)}


def scene(task, split, inputs, *, online=False, judge=False, **meta):
    return dict(
        task=task,
        split=split,
        files=inputs,
        missing=[k for k, present in inputs.items() if not present],
        online=online,
        judge=judge,
        language="en",
        modality="text",
        **meta,
    )


def action_json(action):
    value = json.loads(action)
    if not isinstance(value, dict) or not isinstance(value.get("arguments", {}), dict):
        raise ValueError('Expected {"name":"...", "arguments":{...}}')
    return value["name"], value.get("arguments", {})


class Session:
    done = False
    image = None
    description = (
        'Send an action as a JSON string {"name":"tool name","arguments":{...}}. Call repeatedly as needed.'
    )

    def __init__(self, context, stack):
        self.ctx = context
        self.scene = context["scene"]
        self.task = self.scene["task"]
        self.history = []
        self.stack = stack
        self.start()

    def spec(self):
        return dict(
            task=self.task,
            description=self.description,
            prompt=self.prompt,
            image=self.image,
            fixture=self.fixture,
            termination_reason=getattr(self, "termination_reason", None),
        )

    def invoke(self, action):
        start = time.monotonic_ns()
        try:
            if self.done:
                raise ValueError("Episode already ended")
            result = dict(ok=True, observation=self.step(action))
        except (ValueError, KeyError, TypeError) as exc:
            result = dict(ok=False, error=str(exc)[:512])
        result.update(done=self.done, start_ns=start, end_ns=time.monotonic_ns())
        if self.done:
            result["termination_reason"] = getattr(self, "termination_reason", "environment")
        self.history.append(dict(action=action, **result))
        return result


def outcome(metrics, *, raw=None, error=None):
    return {
        "status": "failed" if error else "completed",
        "error": error,
        "native_metrics": metrics,
        "native": metrics if raw is None else raw,
    }
