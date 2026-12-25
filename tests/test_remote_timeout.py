import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent_runtime_toolkits.remote.plan import model_env
from agent_runtime_toolkits.remote.scenes import Worker
from agent_runtime_toolkits.remote.server import Run, Handler


class RemoteTimeoutTests(unittest.TestCase):
    def test_execution_budget(self):
        from agent_runtime_toolkits.remote.plan import execution_seconds, FINALIZE_SECONDS, ConfigError
        self.assertEqual(execution_seconds(None), 900)
        self.assertEqual(execution_seconds(30), 30)
        self.assertEqual(FINALIZE_SECONDS, 600)
        for value in (0, -1, 901, float("nan"), True):
            with self.assertRaises(ConfigError):
                execution_seconds(value)

    @patch("agent_runtime_toolkits.remote.client.time.sleep")
    def test_busy_upload_is_bounded_and_preserves_spool(self, sleep):
        import tempfile
        from pathlib import Path
        from agent_runtime_toolkits.remote.client import upload
        from agent_runtime_toolkits.remote.plan import CONTROL_BUSY, ConfigError, encode
        with tempfile.TemporaryDirectory() as folder, patch("http.client.HTTPConnection") as conn:
            state = dict(id="one", folder=folder, url="http://local", key="key", upload_timeout_s=720)
            response = conn.return_value.getresponse.return_value
            response.status = 409
            response.read.return_value = encode(CONTROL_BUSY)
            with self.assertRaisesRegex(ConfigError, "--upload-only"):
                upload(state, {"run_id": "one"})
            self.assertEqual(conn.call_count, 3)
            self.assertEqual(conn.call_args.kwargs["timeout"], 720)
            self.assertTrue((Path(folder) / "pending.json").is_file())
            response.read.return_value = b'{"error":"Other conflict"}'
            with self.assertRaisesRegex(ConfigError, "Other conflict"):
                upload(state, {"run_id": "one"})
            self.assertEqual(conn.call_count, 4)

    @patch("agent_runtime_toolkits.remote.client.MAX_BODY_BYTES", 200)
    def test_large_upload_keeps_source_and_marks_incomplete(self):
        import json
        import tempfile
        from pathlib import Path
        from agent_runtime_toolkits.remote.client import upload

        with tempfile.TemporaryDirectory() as folder, patch("agent_runtime_toolkits.remote.client.request") as send:
            state = dict(id="one", folder=folder, url="http://local", key="key")
            send.return_value = dict(run_id="one", case="001-pi-test-1", status="ok", task_id="test")
            raw = {"run_id": "one", "detail.raw": "A" * 256, "fast.bin": "abc"}
            upload(state, raw)
            self.assertEqual(json.loads((Path(folder) / "pending.json").read_bytes()), raw)
            self.assertEqual(json.loads(send.call_args.args[2]),
                             {"run_id": "one", "decode_error": True, "fast.bin": "abc"})

    @patch("urllib.request.getproxies", return_value={"https": "http://localhost:8123"})
    def test_model_ignores_proxy_environment(self, proxies):
        model = SimpleNamespace(base_url="https://model.example/v1")
        self.assertFalse(any("proxy" in k.lower() for k in model_env(model, "dummy")))
        proxies.assert_not_called()

    @patch("agent_runtime_toolkits.remote.scenes.EXCHANGE_SECONDS", 0.1)
    def test_blocked_worker_is_killed(self):
        worker = Worker.__new__(Worker)
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as worker.process:
            with self.assertRaises(TimeoutError):
                worker.exchange(op="open")
            self.assertLess(worker.process.wait(timeout=1), 0)

    @patch("agent_runtime_toolkits.remote.server.request")
    def test_failed_open_skips_finalize(self, request):
        run = Mock(monitor=None, connection=None, session_url="http://local", id="one",
                   failure="initialization:TimeoutError")
        Run.close(run)
        request.assert_called_once_with("http://local/one", "DELETE", key=run.host.service_key, timeout=5)

    def test_control_busy(self):
        handler = Mock(headers={"Content-Length": "0"})
        handler.server.role = "control"
        host = handler.server.host
        host.base = {"workloads": []}
        host.lock.acquire.return_value = False
        Handler.do_POST(handler)
        self.assertEqual(handler.reply.call_args.args[1], 409)
        host.control.assert_not_called()

    def test_idle_is_relative_to_last_progress(self):
        run = Run.__new__(Run)
        run.last_progress = 2000
        with patch("agent_runtime_toolkits.remote.server.time.monotonic", return_value=2600):
            self.assertEqual(run.idle_remaining(), 0)
            run.last_progress = 2599
            self.assertEqual(run.idle_remaining(), 599)

    @patch("agent_runtime_toolkits.remote.server.request")
    def test_unanswered_alfworld_tool_exit(self, request):
        request.return_value = dict(tools=[], network=[], final={})
        for reason in (None, "environment", "step_limit"):
            run = Mock(monitor=None, connection=None, session_url="http://local", id="one",
                       w="alfworld-visual", plan={"calibration": False}, failure=None,
                       termination_reason=reason, network=[],
                       requests=[dict(request_id="r", ok=True, calls=[dict(name="workload")])])
            Run.close(run)
            self.assertEqual(run.failure, "agent_exit" if reason is None else None)

    def test_only_submit_to_done_counts(self):
        import json
        import tempfile
        from pathlib import Path
        from agent_runtime_toolkits.remote import client

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["cc", "-pthread", Path(client.__file__).with_name("meter.c"),
                            "-o", root / "meter"], check=True)
            for duration, timeout in (("2", True), ("0.02", False)):
                command = f"sleep 0.3; printf RS >&3; sleep {duration}; printf D >&3; sleep 0.3"
                (root / "agent.sh").write_text(command, encoding="utf8")
                subprocess.run([root / "meter", "-", "0", "0", "0", "0.2", "-", "-", "/bin/true", "-"],
                               cwd=root, timeout=4, check=True)
                meter = json.loads((root / "meter.json").read_bytes())
                self.assertIn("task_submit", meter)
                self.assertEqual("task_done" in meter, not timeout)
                self.assertEqual(meter["cancelled"], 14 if timeout else 0)
                self.assertEqual(meter.get("timeout_stage"), "task" if timeout else None)

    def test_meter_failure_returns_to_controller(self):
        from pathlib import Path
        import tempfile
        from agent_runtime_toolkits.remote import client

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["cc", "-pthread", Path(client.__file__).with_name("meter.c"),
                            "-o", root / "meter"], check=True)
            (root / "agent.sh").write_text("exit 0", encoding="utf-8")
            for original, failure in (("missing", "restore_cgroup"), ("-", "meter_open")):
                if original == "-":
                    (root / "meter.json").unlink()
                    (root / "meter.json").mkdir()
                proc = subprocess.run([root / "meter", "-", "0", "0", "0", "1", "-", original,
                                       "/bin/sh", "-c", 'echo "$ART_METER_FAILURE"'],
                                      cwd=root, timeout=4, check=True, capture_output=True, encoding="utf-8")
                self.assertEqual(proc.stdout.strip(), failure)

    def test_meter_idle_probe(self):
        import os
        from pathlib import Path
        import tempfile
        from agent_runtime_toolkits.remote import client

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["cc", "-pthread", Path(client.__file__).with_name("meter.c"),
                            "-o", root / "meter"], check=True)
            (root / "agent.sh").write_text("exec sleep 10\n")
            probe = root / "probe"
            for code, expected in ((10, 1), (1, 2), (11, 0)):
                probe.write_text(f'#!/bin/sh\nif [ "$3" = --check-idle ]; then exit {code}; fi\n')
                probe.chmod(0o700)
                if code == 11:
                    (root / "agent.sh").write_text("exec sleep 1.5\n")
                subprocess.run([root / "meter", "-", "0", "0", "0", "0", "-", "-", probe, "-m", "client"],
                               cwd=root, env=dict(os.environ, ART_IDLE_WINDOW="0"), timeout=5, check=True)
                import json
                meter = json.loads((root / "meter.json").read_text())
                self.assertEqual(meter["idle_failure"], expected)
                self.assertEqual(meter["exit_code"], 137 if expected else 0)
