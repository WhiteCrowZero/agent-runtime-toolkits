"""Exercise the scoring CLI with sealed archives, independently of Harness execution."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.tasks.tb21 import WORKSPACE_TASKS, scorer_for, workspace_paths

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT.parent / "workloads/terminal-bench-2.1"
COMMAND = [sys.executable, ROOT / "scoring/score.py"]


def workspace(root, files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        directory = tarfile.TarInfo(root)
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        tar.addfile(directory)
        for name, content in files.items():
            member = tarfile.TarInfo(f"{root}/{name}")
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
    return data.getvalue()


class WorkspaceScoring(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def archive(self, task_id, files=None, *, omit=None):
        archive = RunArchive.create(self.root, "example", [])
        archive.transition("preparing")
        archive.write_json("inputs.json", {"dataset": "terminal-bench-2.1", "task_id": task_id,
                                           "submission_type": "app_tar", "scorer": scorer_for(task_id)})
        archive.write_json("config.resolved.json", {})
        archive.write_json("environment.json", {})
        artifacts = ["inputs.json", "config.resolved.json", "environment.json", "result.json"]
        for name, source in workspace_paths(task_id).items():
            if name != omit:
                artifacts.append("submission/" + name)
                archive.write_bytes(artifacts[-1], workspace(Path(source).name, (files or {}) if name == "app.tar" else {}))
        archive.transition("finalizing")
        archive.write_json("result.json", {"execution_status": "completed", "submission_status": "saved",
                                          "validation_status": "not_run"})
        archive.seal(tuple(artifacts))
        return archive

    def grade(self, *paths, code):
        result = subprocess.run([*COMMAND, *paths], capture_output=True, text=True)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        if result.returncode != code:
            for row in rows:
                if "score_id" in row:
                    log = self.root / "scores" / row["reference"] / row["score_id"] / "pytest.log"
                    if log.is_file():
                        self.fail(result.stdout + log.read_text(errors="replace")[-1800:])
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return rows

    def test_missing_required_artifacts_and_explicit_root(self):
        for task, extra in [("build-pmars", "local-bin.tar"), ("build-cython-ext", "site-packages.tar"),
                            ("headless-terminal", "site-packages.tar")]:
            self.archive(task, omit=extra)
        rows = self.grade(self.root / "example", code=2)
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertIn("Incomplete submission manifest", row["error"])
            self.assertIn(".tar", row["error"])
            report = self.root / "scores" / row["reference"] / row["score_id"] / "report.json"
            self.assertEqual(json.loads(report.read_bytes())["error"], row["error"])
            self.assertNotIn("reward", row)
        a, b = self.archive("regex-log"), self.archive("fix-git")
        rows = self.grade("--tb21-root", self.root / "missing", a.path, b.path, code=2)
        self.assertEqual([r["reference"] for r in rows], [a.reference, b.reference])
        for row in rows:
            self.assertEqual(row["status"], "error")
            self.assertIn("missing/terminal-bench-2-1", row["error"])
            self.assertNotIn("reward", row)

    def check_suite(self, task, files=None, *, passed=False):
        archive = self.archive(task, files)
        row, = self.grade("--tb21-root", DATASET, archive.path, code=0 if passed else 1)
        self.assertEqual(row["reward"], int(passed))
        out = self.root / "scores" / archive.reference / row["score_id"]
        self.assertTrue((out / "ctrf.json").is_file())
        archive.verify()

    @unittest.skipUnless(os.getenv("ART_TEST_TB21_WORKSPACE") == "1", "requires TB2.1 R verifier image")
    def test_sampler(self):
        self.check_suite("adaptive-rejection-sampler")

    @unittest.skipUnless(os.getenv("ART_TEST_TB21_WORKSPACE") == "1", "requires TB2.1 verifier images")
    def test_original_suites(self):
        tasks = (DATASET / "first-batch/tasks.txt").read_text().splitlines()
        self.assertEqual(set(tasks), WORKSPACE_TASKS | {"log-summary-date-ranges"})
        self.assertEqual(len(tasks), 20)
        terminal = DATASET / "terminal-bench-2-1/headless-terminal"
        example = {"base_terminal.py": (terminal / "environment/base_terminal.py").read_bytes(),
                   "headless_terminal.py": (terminal / "solution/headless_terminal.py").read_bytes()}
        with self.subTest(task="headless-terminal"):
            self.check_suite("headless-terminal", example, passed=True)
        for task in sorted(WORKSPACE_TASKS - {"adaptive-rejection-sampler", "headless-terminal"}):
            with self.subTest(task=task):
                self.check_suite(task)

    @unittest.skipUnless(os.getenv("ART_TEST_TB21_WORKSPACE") == "1", "requires TB2.1 verifier images")
    def test_bad_tar_is_not_a_wrong_answer(self):
        archive = self.archive("regex-log", {"../../outside": b"invalid"})
        row, = self.grade(archive.path, code=2)
        self.assertEqual(row["status"], "error")
        self.assertNotIn("reward", row)
        self.assertFalse((self.root / "outside").exists())
