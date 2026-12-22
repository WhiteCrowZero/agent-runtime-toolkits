import json
from pathlib import Path
import tempfile
import unittest

from pack import collect, payload, portable


class PackTests(unittest.TestCase):
    def test_metadata(self):
        obj = {"version": {"commit": "ref"}, "group": '{"task_sha256":"old","mode":"test"}', "score": 0}
        self.assertEqual(portable(obj), {"version": {}, "group": '{"mode":"test"}', "score": 0})

    def test_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            batch = root / "experiment"
            batch.mkdir()
            plan = dict(layout_version=7, batch_id="one", cases={"a": ["pi", "simuhome", "1"]})
            (batch / "plan.json").write_text(json.dumps(plan))
            wanted = ["experiment/plan.json", "experiment/a/run/result.json",
                      "experiment/a/run/instances/pi/resources/light.jsonl", "scores/one/run/e/report.json"]
            for rel in wanted[1:] + ["experiment/private.json", "scores/other/run/e/report.json",
                                    "scores/one/run/.tmp/report.json"]:
                path = root / rel
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text("{}")
            (batch / "a/run/alias.json").symlink_to(batch / "private.json")
            self.assertEqual(set(dict(collect(batch))), set(wanted))
            media = batch / "a/run/media"
            media.mkdir()
            frame = media / "frame_000000.png"
            png = b"\x89PNG\r\n\x1a\n"
            frame.write_bytes(png)
            (media / "private.png").write_bytes(png)
            (media / "frame_000001.png").symlink_to(frame)
            packed = dict(collect(batch))
            key = "experiment/a/run/media/frame_000000.png"
            self.assertEqual(set(packed), set(wanted) | {key})
            self.assertEqual(payload(packed[key]), png)
            plan["batch_id"] = ".."
            (batch / "plan.json").write_text(json.dumps(plan))
            with self.assertRaises(ValueError):
                list(collect(batch))
