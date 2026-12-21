import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent_runtime_toolkits.remote.plan import model_env
from agent_runtime_toolkits.remote.scenes import Worker
from agent_runtime_toolkits.remote.server import Run, Handler


class RemoteTimeoutTests(unittest.TestCase):
    @patch("urllib.request.getproxies", return_value={"https": "http://localhost:8123"})
    def test_model_proxy_and_bypass(self, proxies):
        model = SimpleNamespace(base_url="https://model.example/v1")
        with patch("urllib.request.proxy_bypass", return_value=False):
            self.assertEqual(model_env(model, "dummy")["HTTPS_PROXY"], proxies.return_value["https"])
        with patch("urllib.request.proxy_bypass", return_value=True):
            self.assertNotIn("HTTPS_PROXY", model_env(model, "dummy"))

    @patch("agent_runtime_toolkits.remote.scenes.EXCHANGE_SECONDS", 0.1)
    def test_blocked_worker_is_killed(self):
        worker = Worker.__new__(Worker)
        worker.live_user = True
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
