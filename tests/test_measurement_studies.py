import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.calibrate_collectors import compare
from scripts.observer_report import paired, report


class StudyTests(TestCase):
    def test_zero_baseline_and_tolerance(self):
        values = paired([(0, 10), (100, 103), (100, 95)])
        self.assertEqual(values["absolute"], dict(n=3, median=3, iqr=7.5))
        self.assertEqual(values["relative"]["n"], 2)
        self.assertAlmostEqual(values["relative"]["median"], -0.01)
        self.assertIsNone(compare(0, 9, 0.05)["relative_error"])
        self.assertTrue(compare(100, 105, 0.05)["within_tolerance"])
        self.assertFalse(compare(100, 94, 0.05)["within_tolerance"])

    def test_invalid_trials_stay_in_denominator(self):
        def read(data, row):
            row.update(resources={}, success=row["good"], measurements={"wall_ns": 10})

        with TemporaryDirectory() as tmp, patch("scripts.observer_report.measurements", read):
            study = Path(tmp) / "studies" / "one"
            study.mkdir(parents=True)
            rows = [
                dict(
                    pair=n,
                    warmup=n == 0,
                    harness="pi",
                    case="touch",
                    recording="tape",
                    good=True,
                    variant=v,
                    reference=f"{n}-{v}",
                )
                for n in range(7)
                for v in ("off", "standard200")
            ]

            def summary():
                (study / "journal.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
                return report(study)["summary"]["standard200"]

            self.assertTrue(summary()["candidate"])
            rows[-1]["good"] = False
            stats = summary()
            self.assertEqual((stats["attempted"], stats["valid"]), (6, 5))
            self.assertFalse(stats["candidate"])
            rows[-1]["recording"] = "other"
            with self.assertRaisesRegex(ValueError, "one nonempty study"):
                summary()
