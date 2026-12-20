from unittest import TestCase

from scripts.calibrate_collectors import compare


class StudyTests(TestCase):
    def test_zero_baseline_and_tolerance(self):
        self.assertIsNone(compare(0, 9, 0.05)["relative_error"])
        self.assertTrue(compare(100, 105, 0.05)["within_tolerance"])
        self.assertFalse(compare(100, 94, 0.05)["within_tolerance"])
