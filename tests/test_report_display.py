import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from agent_runtime_toolkits.cli import main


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
        self.assertIn("absent", lines[4])
        self.assertIn("…", lines[5])
        self.assertIn("--page 2", lines[-1])
        self.assertEqual(len(self.render("--page", "3").splitlines()), 6)

    def test_json(self):
        self.assertNotIn("cases", json.loads(self.render("--json")))
        self.assertEqual(len(json.loads(self.render("--json", "--details"))["cases"]), 21)
