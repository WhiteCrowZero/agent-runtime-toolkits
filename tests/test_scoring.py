import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive


class ScoringTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = RunArchive.create(self.root, "score-check", [])
        self.archive.transition("preparing")
        self.archive.write_json("inputs.json", {"dataset": "terminal-bench-2.1", "task_id": "other",
                                                "scorer": None, "submission_type": "app_tar"})
        self.archive.write_bytes("submission/app.tar", b"fixture")
        self.archive.write_json("config.resolved.json", {})
        self.archive.write_json("environment.json", {})
        self.archive.transition("finalizing")
        self.archive.write_json("result.json", {"execution_status": "completed", "validation_status": "not_run",
                                                "submission_status": "saved"})
        self.archive.seal(("config.resolved.json", "environment.json", "inputs.json", "result.json",
                           "submission/app.tar"))

    def score(self):
        command = Path(__file__).resolve().parents[1] / "scoring/score.py"
        result = subprocess.run([sys.executable, command, self.archive.path], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        return json.loads(result.stdout)

    def test_tampered_submission_is_not_scored(self):
        (self.archive.path / "submission/app.tar").write_bytes(b"different")
        with self.assertRaisesRegex(ArchiveError, "digest"):
            self.archive.verify()
        result = self.score()
        self.assertEqual(result["status"], "error")
        self.assertNotIn("reward", result)

    def test_unsupported_is_not_wrong_and_regrading_is_independent(self):
        manifest = (self.archive.path / "manifest.json").read_bytes()
        a, b = self.score(), self.score()
        self.assertEqual(a["status"], "unsupported")
        self.assertNotIn("reward", a)
        self.assertNotEqual(a["score_id"], b["score_id"])
        self.assertEqual(manifest, (self.archive.path / "manifest.json").read_bytes())
