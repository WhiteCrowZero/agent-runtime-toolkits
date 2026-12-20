import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_runtime_toolkits.collectors.harness_session import _last_periodic_line, _wait_for_sampler
from agent_runtime_toolkits.runtimes.docker import DockerError, Image, start_sampler


class SamplerTests(unittest.TestCase):
    def test_sampler_uses_control_directory_owner_without_capabilities(self):
        image = Image("sha256:" + "a" * 64, "linux", "amd64", ())
        with tempfile.TemporaryDirectory() as directory, patch(
            "agent_runtime_toolkits.runtimes.docker.docker", return_value="b" * 64,
        ) as docker:
            owner = Path(directory).stat()
            start_sampler(image, "c" * 64, 17, directory, 200, 20, "test")
            args = docker.call_args.args
            self.assertEqual(args[args.index("--user") + 1], f"{owner.st_uid}:{owner.st_gid}")
            self.assertEqual(args[args.index("--cap-drop") + 1], "ALL")

    def test_waiting_for_dead_sampler_surfaces_its_logs(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "agent_runtime_toolkits.collectors.harness_session.container_state", return_value={"Running": False},
        ), patch("agent_runtime_toolkits.collectors.harness_session.docker", return_value="PermissionError") as docker:
            with self.assertRaisesRegex(DockerError, "sampler-ready: PermissionError"):
                _wait_for_sampler("b" * 64, Path(directory) / "sampler-ready")
            self.assertTrue(docker.call_args.kwargs["include_stderr"])

    def test_last_periodic_line_skips_unavailable_counters_and_incomplete_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "samples.raw.jsonl"
            raw.write_text(
                '{"t_mono_ns": 1, "files": {"cpu.stat": {"availability": "ok"}}}\n'
                '{"t_mono_ns": 2, "files": {"cpu.stat": {"availability": "unsupported"}}}\n'
                '{"t_mono_ns": ',
                encoding="utf-8",
            )
            self.assertEqual(_last_periodic_line(raw), 1)


if __name__ == "__main__":
    unittest.main()
