import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from agent_runtime_toolkits.archive.recovery import recover
from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive


class ArchiveLifecycleTests(unittest.TestCase):
    def test_stream_flushes_ordered_records_and_tracks_phases(self) -> None:
        with TemporaryDirectory() as temporary:
            archive = RunArchive.create(Path(temporary), "stream-test", [])
            archive.transition("preparing")
            archive.transition("running")
            with archive.jsonl("events.jsonl") as append:
                self.assertEqual(append({"event": "start"}), 1)
                self.assertEqual(append({"event": "finish"}), 2)
                saved = (archive.path / "events.jsonl").read_text(encoding="utf-8").splitlines()
                self.assertEqual([json.loads(record)["seq"] for record in saved], [1, 2])
            with self.assertRaises(FileExistsError):
                with archive.jsonl("events.jsonl"):
                    self.fail("A second writer replaced the stream")
            archive.transition("finalizing")
            with self.assertRaises(ArchiveError):
                archive.transition("running")
            self.assertEqual(archive.inspect()["manifest"]["lifecycle"], "finalizing")

    @unittest.skipUnless(sys.platform == "linux", "writer identity requires Linux procfs")
    def test_recovery_previews_then_seals_a_dead_writer(self) -> None:
        program = (
            "from pathlib import Path\n"
            "import os,sys\n"
            "from agent_runtime_toolkits.archive.store import RunArchive\n"
            "archive=RunArchive.create(Path(sys.argv[1]), 'recovery-test', [])\n"
            "archive.transition('preparing')\n"
            "archive.transition('running')\n"
            "archive.write_bytes('stdout.log', b'partial evidence\\n')\n"
            "print(archive.reference, flush=True)\n"
            "os._exit(0)\n"
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            external = subprocess.run(
                (sys.executable, "-c", program, str(root)), capture_output=True, text=True, check=True,
            )
            reference = external.stdout.strip()
            archive = RunArchive.open(root, reference)
            active = RunArchive.create(root, "active-test", [])
            preview = {entry["reference"]: entry for entry in recover(root, apply=False)}
            self.assertTrue(preview[reference]["eligible"])
            self.assertFalse(preview[active.reference]["eligible"])
            self.assertEqual(archive.inspect()["manifest"]["lifecycle"], "running")
            applied = {entry["reference"]: entry for entry in recover(root, apply=True)}
            self.assertTrue(applied[reference]["applied"])
            self.assertFalse(applied[active.reference]["applied"])
            self.assertEqual(archive.inspect()["result"]["execution_status"], "interrupted")
            self.assertEqual((archive.path / "stdout.log").read_bytes(), b"partial evidence\n")
            self.assertGreaterEqual(archive.verify(), 7)
