"""Storage tests use only newly created, unsealed fixture runs."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.harness_layout import finalize_resources
from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive


class HarnessLayoutTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.archive = RunArchive.create(Path(temp.name), "layout", [{"instance_id": "fixture"}])
        self.archive.transition("preparing")
        self.folder = self.archive.path / "instances/fixture"
        self.control = self.folder / "control"
        self.raw = self.control / "tool-snapshots"
        (self.raw / "pending").mkdir(parents=True)
        self.resources = self.folder / "resources"
        self.stream = self.resources / "tool-snapshots.jsonl"
        self.before, self.after, self.late = "c" * 32, "a" * 32, "b" * 32
        self.payloads = {}
        for time, key in enumerate([self.before, self.after, self.late]):
            payload = {"t_mono_ns": 10**18 + time, "files": {"cpu.stat": {"text": "usage_usec 0\n"}},
                       "processes": [], "unavailable": None}
            self.payloads[key] = payload
            (self.raw / f"{key}.json").write_text(json.dumps(payload))
        self.calls = self.folder / "trace/tool-calls.jsonl"
        self.calls.parent.mkdir()
        keys = {"event_id": "evt", "turn_id": 3, "request_id": "3.1", "tool_call_id": "call"}
        (self.calls.parent / "events.jsonl").write_text(json.dumps({**keys, "phase": "tool_execute"}) + "\n")
        (self.calls.parent / "model-requests.jsonl").touch()
        (self.calls.parent / "context-snapshots.jsonl").touch()
        self.calls.write_text(json.dumps({
            **keys, "before_snapshot_id": self.before, "after_snapshot_id": self.after,
        }) + "\n")
        self.archive.transition("finalizing")

    def test_stream_is_lossless_and_only_verified_replies_are_removed(self):
        data = b'{"raw":1}\n{"raw":2}\n'
        (self.control / "samples.raw.jsonl").write_bytes(data)
        (self.control / "sampler-ready").touch()
        finalize_resources(self.archive, "fixture")
        self.assertFalse(self.control.exists())
        self.assertEqual((self.resources / "container-samples.jsonl").read_bytes(), data)
        rows = [json.loads(line) for line in self.stream.read_text().splitlines()]
        self.assertEqual([r["boundary"] for r in rows], ["before", "after", None])
        self.assertEqual([r["tool_event_id"] for r in rows], ["evt", "evt", None])
        self.assertEqual({r["snapshot_id"]: r["snapshot"] for r in rows}, self.payloads)
        for name in ["config.resolved.json", "environment.json", "inputs.json", "result.json"]:
            self.archive.write_json(name, {})
        self.archive.seal(tuple(p.relative_to(self.archive.path).as_posix() for p in self.archive.path.rglob("*")
                                if p.is_file() and p.name != "manifest.json"), {})
        self.archive.verify()
        self.stream.write_text("".join(json.dumps(row) + "\n" for row in rows[:2]))
        with self.assertRaisesRegex(ArchiveError, "snapshot count"):
            self.archive.verify()

    def test_broken_timeline_reference_retains_live_replies(self):
        self.calls.write_text(self.calls.read_text().replace("3.1", "3.2"))
        with self.assertRaisesRegex(ArchiveError, "timeline reference"):
            finalize_resources(self.archive, "fixture")
        self.assertTrue((self.raw / f"{self.before}.json").is_file())

    def test_duplicate_reference_fails_before_removal(self):
        self.calls.write_text(self.calls.read_text().replace(self.after, self.before))
        with self.assertRaisesRegex(ArchiveError, "Duplicate"):
            finalize_resources(self.archive, "fixture")
        self.assertEqual(len(list(self.raw.glob("*.json"))), 3)
        self.assertFalse(self.stream.exists())

    def test_missing_reply_is_not_replaced_by_a_nearby_snapshot(self):
        (self.raw / f"{self.before}.json").unlink()
        with self.assertRaisesRegex(ArchiveError, "Missing"):
            finalize_resources(self.archive, "fixture")
        self.assertTrue((self.raw / f"{self.late}.json").is_file())
        self.assertFalse(self.stream.exists())

    def test_corrupt_payload_or_failed_write_retains_replies(self):
        with patch("agent_runtime_toolkits.archive.harness_layout._write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                finalize_resources(self.archive, "fixture")
        self.assertFalse(self.stream.exists())
        (self.raw / f"{self.after}.json").write_text("{")
        with self.assertRaises(ValueError):
            finalize_resources(self.archive, "fixture")
        self.assertFalse(self.stream.exists())
        self.assertTrue((self.raw / f"{self.before}.json").exists())

    def test_moved_archives_and_previous_layout(self):
        from shutil import copytree
        finalize_resources(self.archive, "fixture")
        for name in ["config.resolved.json", "environment.json", "inputs.json", "result.json"]:
            self.archive.write_json(name, {})
        self.archive.seal(tuple(p.relative_to(self.archive.path).as_posix() for p in self.archive.path.rglob("*")
                                if p.is_file() and p.name != "manifest.json"))
        for version in (2, 3):
            with TemporaryDirectory() as root:
                moved = RunArchive.open(Path(root), self.archive.reference)
                copytree(self.archive.path, moved.path)
                manifest = moved._manifest()
                manifest["harness_layout_version"] = version
                moved.write_json("manifest.json", manifest)
                self.assertEqual(moved.verify(), self.archive.verify())
                (moved.path / "instances/fixture/resources/tool-snapshots.jsonl").unlink()
                with self.assertRaises(ArchiveError):
                    moved.verify()
