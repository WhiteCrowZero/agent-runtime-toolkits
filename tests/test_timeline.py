from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.timeline import union_duration
from agent_runtime_toolkits.runner import run_smoke


class TimelineTests(unittest.TestCase):
    def test_overlap_and_intervals_outside_window(self) -> None:
        durations = [(95, 111), (108, 115), (118, 230), (250, 270)]
        self.assertEqual(union_duration(durations, (100, 120)), 17)
        self.assertEqual(union_duration(durations, (90, 90)), 0)

class PortableArchiveTests(unittest.TestCase):
    def test_moved_archive_reads_with_the_same_reference(self) -> None:
        with TemporaryDirectory() as source, TemporaryDirectory() as destination:
            run = run_smoke(Path(source))
            original = RunArchive.open(Path(source), run["reference"])
            moved = RunArchive.open(Path(destination), run["reference"])
            shutil.copytree(original.path, moved.path)
            self.assertEqual(moved.verify(), original.verify())
            self.assertEqual(moved.inspect()["result"], original.inspect()["result"])
