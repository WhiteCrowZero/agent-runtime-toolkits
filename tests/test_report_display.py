import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from agent_runtime_toolkits.cli import main
from agent_runtime_toolkits.remote.display import _score


class ReportDisplayTest(unittest.TestCase):
    def render(self, *flags):
        row = dict(harness="pi", workload="simuhome", trial=1, status="ok",
                   evaluation_status="completed", collection_complete=True)
        cases = [dict(row, task_id=str(i) + "x" * 180) for i in range(20)]
        cases.append(dict(row, task_id="absent", status="missing", evaluation_status="not_started"))
        report = dict(ok=False, batch_id="batch", mode="real", expected=21, execution_completed=20,
                      failures=[], not_started=["absent"], verified_archives=20, collection_complete=20,
                      evaluation_completed=20, evaluation_errors=0, comparable=20, cases=cases)
        with patch("agent_runtime_toolkits.remote.evidence.report", return_value=report), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["edge-report", "batch", *flags]), 1)
        return out.getvalue()

    def test_compact(self):
        self.assertEqual(len(self.render().splitlines()), 3)
        lines = self.render("--details").splitlines()
        self.assertEqual(len(lines), 15)
        self.assertEqual(lines[3].split(), "Harness Workload Trial / task Run Score Termination".split())
        self.assertIn("absent", lines[4])
        self.assertTrue(lines[4].endswith("not_started -"))
        self.assertIn("…", lines[5])
        self.assertIn("--page 2", lines[-1])
        self.assertEqual(len(self.render("--page", "3").splitlines()), 6)

    def test_phase_summary(self):
        from agent_runtime_toolkits.remote.display import phase_line
        phase = dict(wall_ns=1_250_000_000, cpu_us=250_000, sampled_peak_bytes=2**20)
        line = phase_line({"lifecycle": {"phases": {"startup": phase}}})
        self.assertIn("启动 1.25s / 0.25s / 1.00MiB", line)
        self.assertIn("执行 -s / -s / -MiB", line)

    def test_native_scores(self):
        for workload, metrics, score in [
            ("simuhome", {"score": 0}, 0),
            ("tau2-bench", {"reward": 0.5}, 0.5),
            ("alfworld-visual", {"average_points": 1.0}, 1.0),
        ]:
            row = dict(workload=workload, native_metrics=metrics, evaluation_status="completed")
            self.assertEqual(_score(row), score)
            self.assertEqual(_score(dict(row, evaluation_status="failed")), "failed")

    def test_json(self):
        self.assertNotIn("cases", json.loads(self.render("--json")))
        self.assertEqual(len(json.loads(self.render("--json", "--details"))["cases"]), 21)
