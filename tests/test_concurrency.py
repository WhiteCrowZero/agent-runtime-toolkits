import unittest

from agent_runtime_toolkits.concurrency import _memory_overlap


class ConcurrentMemoryTests(unittest.TestCase):
    def test_peak_does_not_add_peaks_at_different_times(self):
        first = [(100, 20), (200, 10), (300, 10)]
        second = [(100, 5), (200, 30), (300, 5)]
        self.assertEqual(_memory_overlap([first, second], 50), {"peak_bytes": 40, "aligned_readings": 3})

    def test_non_overlapping_series_leave_peak_unavailable(self):
        self.assertEqual(_memory_overlap([[(100, 20)], [(200, 30)]], 50),
                         {"peak_bytes": None, "aligned_readings": 0})
