import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from agent_runtime_toolkits.remote.evidence import check_run, lines, seal
from agent_runtime_toolkits.remote.stream import has_image


class MediaArchive(unittest.TestCase):
    def test_seal_and_review_repeated_frames(self):
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        image = dict(type="image", mimeType="image/png", data=png)
        part = dict(type="image_url", image_url=dict(url="data:image/png;base64," + png, detail="high"))
        with tempfile.TemporaryDirectory() as tmp:
            case, uid, w = "000001-pi-alfworld-visual-1", "a" * 32, "alfworld-visual"
            root = Path(tmp) / case / uid
            scene = dict(split="test", online=True, judge=False)
            plan = dict(batch_id="b" * 32, cases={case: ["pi", w, "task"]}, scenes={w + "/task": scene},
                        harnesses=["pi"], task_sets={w: "visual_eval"}, trials_by_case={case: dict(trial=1)},
                        catalogs={w: dict(entry="native")}, calibration=False, deployment="local", model="demo",
                        mode="fixed_sse", lifecycle="isolated",
                        routes={key: "http://localhost" for key in ("control", "model", w)},
                        collection=dict(harness_interval_ms=200),
                        model_trace=dict(route="gateway", gateway_capture=True))
            tool = dict(session_id=uid, receipt="receipt1", action="look", native_id=None, start_ns=3,
                        end_ns=4, invocation_id="i", result_bytes=342, observation=dict(image=image.copy()))
            request = dict(session_id=uid, request_id="first", turn_id=1, ok=True, dropped_bytes=0,
                           start_ns=1, end_ns=2, feedback=[], request_bytes=345, response_bytes=67,
                           estimated_usd=None, input=dict(model="demo", messages=[dict(content=[part])]),
                           calls=[dict(id="call", name="workload", arguments='{"action":"look"}')])
            messages = [dict(content=[part.copy()]), dict(content="receipt1"), dict(content=[part])]
            last = dict(request, request_id="last", turn_id=2, start_ns=5, end_ns=6, calls=[],
                        feedback=["receipt1"], input=dict(model="demo", messages=messages))
            run = SimpleNamespace(folder=root, case=case, id=uid, w=w, h="pi", n="task", scene=scene,
                                  plan=plan, prompt="look", initial_image=image, failure=None,
                                  requests=[request, last], tools=[tool], network=[], system=[], server_node={},
                                  model="private-model", tool="private-tool", fixture="private-fixture",
                                  host=SimpleNamespace(key="private-control", provider=(None, None)),
                                  final=dict(history=[dict(image=image.copy())], data=dict(initial=image.copy())))
            item = seal(run, dict(meter=dict(exit_code=0)))
            self.assertEqual(item["png_count"], 1)
            ref = "media/frame_000000.png"
            self.assertEqual((root / ref).read_bytes(), base64.b64decode(png))
            for name in ("requests.jsonl", "tools.jsonl", "workload/task.json", "workload/episode.json",
                         "workload/native/input.json", "manifest.json"):
                text = (root / name).read_text()
                self.assertIn(ref, text)
                self.assertNotIn(png, text)
            rows = lines(root / "requests.jsonl")
            msgs = rows[-1]["input"]["messages"]
            self.assertFalse(has_image(msgs))
            self.assertTrue(has_image(msgs, "receipt1", archived=True))
            self.assertEqual(msgs[-1]["content"][0]["image_url"]["detail"], "high")
            self.assertEqual(msgs[-1]["content"][0]["image_url"]["encoded_bytes"], len(png))
            self.assertEqual(lines(root / "tools.jsonl")[0]["result_bytes"], 342)
            report = check_run(Path(tmp), plan, item)
            self.assertTrue(report["archive_ok"])
            self.assertEqual(report["application_bytes_at_server"]["model"], {"rx": 690, "tx": 134})
            path = root / "workload/task.json"
            data = json.loads(path.read_text())
            data["image"]["image_ref"] = "../other.png"
            path.write_text(json.dumps(data))
            self.assertFalse(check_run(Path(tmp), plan, item)["archive_ok"])
