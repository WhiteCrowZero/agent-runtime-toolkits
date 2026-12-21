"""Offline fixtures for native score storage. No real Judge or model."""

import tempfile
import unittest
from pathlib import Path

from agent_runtime_toolkits.remote.evaluation import history, locked, publish, select
from agent_runtime_toolkits.workloads.base import outcome


class NativeScores(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.source = dict(
            workload="unseen", batch_id="batch", run_id="run", input_sha256="abc", manifest_sha256="def"
        )
        self.info = dict(type="native", version="1")

    def save(self, value, info=None):
        with locked(self.folder):
            return publish(self.folder, self.source, info or self.info, lambda: value)

    def test_native_values_and_latest_failure(self):
        self.save(outcome({"reward": 1}))
        values = {"won": False, "reward": 0, "cost": None, "x/y": -2, "series": []}
        second = self.save(outcome(values))
        self.save(outcome({}, error="failed"))
        reports, invalid = history(self.folder, self.source)
        self.assertFalse(invalid)
        self.assertEqual(len(reports), 3)
        self.assertEqual(select(reports), (second, "completed"))
        self.assertEqual(second["native_metrics"], values)

    def test_only_same_source_and_intact_files(self):
        report = self.save(outcome({"reward": 0}))
        wrong = dict(self.source, manifest_sha256="changed")
        self.assertEqual(history(self.folder, wrong), ([], [report["evaluation_id"]]))
        (self.folder / report["evaluation_id"] / "native/result.json").write_text("{}")
        self.assertEqual(history(self.folder, self.source), ([], [report["evaluation_id"]]))

    def test_incompatible_groups_require_selection(self):
        first = self.save(outcome({"score": 1}))
        self.save(outcome({"score": 0.3}), dict(self.info, version="2"))
        reports, _ = history(self.folder, self.source)
        self.assertEqual(select(reports), (None, "selection_required"))
        self.assertEqual(select(reports, first["group"]), (first, "completed"))
