import tempfile
import unittest
from pathlib import Path

from pack import collect


class PackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.run = self.root / "runs/e/r"
        self.score = self.root / "scores/e/r/s"
        for d, names in ((self.run, ("result", "manifest")), (self.score, ("report", "source", "ctrf"))):
            d.mkdir(parents=True)
            for name in names:
                (d / (name + ".json")).write_text("{}")

    def test_kernel_events(self):
        f = self.run / "instances/pi/resources/ebpf.jsonl"
        f.parent.mkdir(parents=True)
        f.write_text("{}")
        self.assertIn("runs/e/r/instances/pi/resources/ebpf.jsonl", dict(collect(self.run)))

    def test_scope_and_direction(self):
        other = self.root / "scores/e/different/s"
        other.mkdir(parents=True)
        (other / "report.json").write_text("{}")
        for root in (self.root / "runs", self.run, self.score, self.run.parent):
            keys = dict(collect(root))
            self.assertIn("runs/e/r/result.json", keys)
            self.assertIn("scores/e/r/s/ctrf.json", keys)
            self.assertEqual(len(keys), 5)
        self.assertEqual(len(dict(collect(self.root))), 6)
        self.assertEqual(len(dict(collect(self.root, only="runs"))), 2)
        self.assertEqual(len(dict(collect(self.root, only="scores"))), 4)

    def test_nested_and_explicit(self):
        (self.root / "scores").rename(self.root / "runs/scores")
        self.assertEqual(len(dict(collect(self.run))), 5)
        self.assertEqual(len(dict(collect(self.root / "runs/scores"))), 5)
        (self.root / "runs/scores").rename(self.root / "elsewhere")
        self.assertEqual(len(dict(collect(self.run))), 2)
        self.assertEqual(len(dict(collect(runs=self.run, scores=self.root / "elsewhere"))), 5)

    def test_symlink_is_not_embedded(self):
        try:
            (self.run / "environment.json").symlink_to(self.run / "manifest.json")
        except OSError:
            self.skipTest("Symlinks unavailable")
        self.assertEqual(len(dict(collect(self.run))), 5)
