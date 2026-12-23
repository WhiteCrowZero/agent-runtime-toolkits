import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


DRIVER = Path(__file__).resolve().parents[1] / "src/agent_runtime_toolkits/edge/pico.mjs"
# Exercise the real driver without starting a gateway or waiting for wall-clock timers.
SCRIPT = """
const timers = new Map();
globalThis.setTimeout = (callback, ms) => {
    const timer = {callback, refresh() {}};
    timers.set(ms, timer);
    return timer;
};
globalThis.clearTimeout = timer => { timer.callback = () => {}; };
globalThis.fetch = async () => ({ok: true});
globalThis.WebSocket = class {
    constructor() { queueMicrotask(() => this.onopen()); }
    send() {
        for (const data of JSON.parse(process.argv[2])) this.onmessage({data: JSON.stringify(data)});
        timers.get(600000).callback();
        process.exit(99);
    }
};
await import(process.argv[1]);
"""


@unittest.skipUnless(shutil.which("node"), "Node required for PicoClaw")
class PicoDriverTest(unittest.TestCase):
    def check_exit(self, events, expected):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "client.json").write_text("{}")
            result = subprocess.run(
                ["node", "--input-type=module", "-e", SCRIPT, DRIVER.as_uri(), json.dumps(events)],
                cwd=folder, timeout=5, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, expected, result.stderr)
            code = Path(folder, "failure.code")
            if expected == 124:
                self.assertEqual(code.read_text(), "idle_timeout")
            elif not expected:
                self.assertFalse(code.exists())

    def test_iteration_limit(self):
        for extra in ({}, {"context_usage": {}}, {"usage": {}}):
            content = "I've reached `max_tool_iterations` without a final response. Increase the limit."
            self.check_exit([{"type": "message.create", "payload": {"content": content, **extra}}], 2)

    def test_final(self):
        for event, field in (("message.create", "context_usage"), ("message.update", "usage")):
            self.check_exit([{"type": event, "payload": {"content": "done", field: {}}}], 0)

    def test_intermediate_messages_wait_for_idle_timeout(self):
        events = [{"type": "typing.stop"}, {"type": "message.update", "payload": {"content": "partial"}}]
        events.append({"type": "message.create", "session_id": "other", "payload": {"content": "done", "usage": {}}})
        for extra in ({"kind": "thought"}, {"kind": "tool_calls"}, {"placeholder": True}):
            events.append({"type": "message.create", "payload": {"content": "...", "usage": {}, **extra}})
        self.check_exit(events, 124)

    def test_native_failed_turn_exits_without_usage(self):
        content = "Error processing message: LLM call failed after retries: API request failed"
        for kind in ("message.create", "message.update"):
            self.check_exit([dict(type=kind, session_id="edge", payload=dict(content=content))], 1)
        self.check_exit([dict(type="message.create", payload=dict(thought=True, content=content))], 124)

    def test_error(self):
        self.check_exit([{"type": "error"}], 1)
