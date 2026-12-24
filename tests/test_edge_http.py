"""Exercise the real HTTP forwarding and retry path without model credentials."""
from contextlib import contextmanager
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest

from agent_runtime_toolkits.collectors import scope
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.edge import gateway, report, runner
from agent_runtime_toolkits.edge.model import ModelConfig


class FaultyUpstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (self.path != "/v1/chat/completions" or data["stream"] is not True
                or data["stream_options"]["include_usage"] is not True
                or self.headers.get("Authorization") != "Bearer local-only"):
            self.send_error(400)
            return
        self.server.bodies.append(data)
        if len(self.server.bodies) <= 2:
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        final = len(self.server.bodies) > 3
        for chunk in gateway.fixed(data, '{"name":"get_rooms"}', final):
            self.wfile.write(b"data: " + gateway.encode(chunk) + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


@contextmanager
def controllers(parent):
    """For HTTP tests without delegation, emulate control files only inside the test directory."""
    if os.environ.get("ART_CGROUP_PARENT"):
        yield
        return
    parent.mkdir()
    (parent / "cgroup.controllers").write_text("memory cpu")
    (parent / "cgroup.subtree_control").write_text("memory cpu")
    mkdir, rmdir = Path.mkdir, Path.rmdir

    def create(folder, *args, **kwargs):
        mkdir(folder, *args, **kwargs)
        if folder.parent == parent:
            (folder / "cgroup.procs").touch()
            (folder / "cpu.stat").write_text("usage_usec 10")
            (folder / "memory.current").write_text("1024")

    def remove(folder):
        if folder.parent == parent:
            for name in ("cpu.stat", "memory.current", "cgroup.procs"):
                (folder / name).unlink()
        rmdir(folder)

    with patch.object(scope, "ROOT", parent), patch.dict(os.environ, ART_CGROUP_PARENT=str(parent)), \
            patch.object(Path, "mkdir", create), patch.object(Path, "rmdir", remove):
        yield


@unittest.skipUnless(os.environ.get("ART_EDGE_HTTP_TEST") == "1", "requires six native SDKs and SimuHome")
class NativeRetry(unittest.TestCase):
    def test_each_harness(self):
        with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), FaultyUpstream) as server:
            model = ModelConfig("gpt-4o", "openai", f"http://127.0.0.1:{server.server_port}/v1", 2.5, 10, "test")
            args = SimpleNamespace(diagnostic_root_pid=False, timeout=None, budget=None, profile="standard")
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                for name in runner.HARNESSES:
                    with self.subTest(harness=name), controllers(Path(tmp) / (name + "-groups")):
                        server.bodies = []
                        result = runner.run(Path("..").resolve(), Path(tmp), name, name,
                                            "simuhome", 1, args, model, "local-only")
                        self.assertTrue(result["ok"], result.get("error"))
                        self.assertEqual(len(server.bodies), 4)
                        self.assertEqual(server.bodies[:3], [server.bodies[0]] * 3)
                        archive = RunArchive.open(Path(tmp), result["reference"])
                        summary = report.case_summary(archive)
                        self.assertEqual(summary["retries"], 2)
                        self.assertEqual(summary["calls"], 1)
                        self.assertEqual(summary["context_links"], 1)
                        self.assertAlmostEqual(summary["estimated_usd"], 0.0007)
                        print(name, "2 HTTP retries, 1 tool, 1 linked response", flush=True)
            finally:
                server.shutdown()
                thread.join()
