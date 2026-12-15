"""Six real local task containers. The model is a deterministic loopback fixture."""
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.archive.streams import open_stream
from agent_runtime_toolkits.batch import load_batch, run_batch

ROOT = Path(__file__).resolve().parents[1]
DUMMY = "offline-p2-fixture-only"
# Fixed responses for two public prompts, no reference patches or dataset tests.
GUARD = 'test -z "$ART_PI_KEY$OPENAI_API_KEY$ART_OPENHANDS_KEY$ART_BOUNDARIES$ART_TOOL_SNAPSHOTS" || exit 33\n'
TB = """awk '
BEGIN {split("today last_7_days last_30_days month_to_date total", p)
       split("ERROR WARNING INFO", s)
       split("2025-08-12 2025-08-06 2025-07-14 2025-08-01 0000-00-00", d)}
{dt=substr(FILENAME,6,10)
 for(i=1;i<=5;i++) for(j=1;j<=3;j++)
 if((i==5 || (dt>=d[i] && dt<="2025-08-12")) && index($0,"[" s[j] "]")) n[i,j]++}
END {print "period,severity,count"
 for(i=1;i<=5;i++) for(j=1;j<=3;j++) print p[i] "," s[j] "," n[i,j]+0}
' logs/*.log > summary.csv"""
LITE = """python - <<'PYTHON'
from pathlib import Path
for name in ('django/db/models/fields/__init__.py', 'django/forms/fields.py'):
    p = Path(name)
    p.write_text(p.read_text().replace('[HH:[MM:]]ss', '[[HH:]MM:]ss'))
PYTHON
printf ok > fixture-new.txt
git add fixture-new.txt && git -c user.name=fixture -c user.email=fixture@example.org commit -qm fixture
printf ok > fixture-untracked.txt"""


class Response(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["content-length"])))
        messages = data["messages"]
        first = not any(m["role"] == "assistant" for m in messages)
        streaming = data.get("stream", False)
        shell = any(t["function"]["name"] == "shell" for t in data["tools"])
        if first:
            name = "shell" if shell else "bash"
            args = {"command": GUARD + (TB if "/app/logs" in str(messages) else LITE)}
        elif shell:
            name, args = "finish", {"message": "Done"}
        else:
            name, args = "bash", {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"}
        call = {"id": "call-1" if first else "call-2", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}
        packet = {"id": "fixture-1" if first else "fixture-2", "model": data["model"],
                  "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if streaming else "application/json")
        self.end_headers()
        if streaming:
            calls = [{"index": 0, **call}]
            if first:
                if "/app/logs" in str(messages):
                    name, args = "read", {"path": "summary.csv"}
                else:
                    name, args = "edit", {"path": "fixture-untracked.txt",
                                          "edits": [{"oldText": "ok", "newText": "edited"}]}
                calls.append({"index": 1, "id": "file-action", "type": "function",
                              "function": {"name": name, "arguments": json.dumps(args)}})
            delta = {"role": "assistant", **({"tool_calls": calls} if first else {"content": "Done"})}
            for part, finish in [(delta, None), ({}, "tool_calls" if first else "stop")]:
                packet.update(object="chat.completion.chunk", choices=[{"index": 0, "delta": part, "finish_reason": finish}])
                self.wfile.write(f"data: {json.dumps(packet)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
            packet.update(object="chat.completion", choices=[{"index": 0, "message": message, "finish_reason": "tool_calls"}])
            self.wfile.write(json.dumps(packet).encode())


def local_matrix(root, port):
    for folder in ("harnesses", "tasks", "matrices"):
        (root / "configs" / folder).mkdir(parents=True)
    for name in ("mini-swe-agent", "pi", "openhands"):
        path = Path(f"configs/harnesses/{name}.toml")
        (root / path).write_text((ROOT / path).read_text().replace("../../../harnesses", str(ROOT.parent / "harnesses")))
    for name in ("tb21", "swe-lite"):
        path = Path(f"configs/tasks/{name}.toml")
        (root / path).write_text((ROOT / path).read_text().replace("../../../workloads", str(ROOT.parent / "workloads")))
    (root / ".env").write_text(f"MODEL_API_KEY_ENV=TEST_KEY\nTEST_KEY={DUMMY}\nMODEL_PROTOCOL=openai\n"
                               f"MODEL_NAME=local/p2-fixture\nMODEL_BASE_URL=http://127.0.0.1:{port}/v1\n")
    path = Path("configs/matrices/three-by-two.toml")
    (root / path).write_text((ROOT / path).read_text().replace("warmups = 1", "warmups = 0")
                             .replace("repetitions = 2", "repetitions = 1")
                             .replace("three-harness-two-tasks", "collection-3x2"))
    return root / path


@unittest.skipUnless(os.getenv("ART_TEST_3X2_DOCKER") == "1", "needs 3 SDKs, both datasets and local Docker images")
class SixCells(unittest.TestCase):
    def check_samples(self, archive, harness, info):
        def rows(path):
            with open_stream(path) as stream:
                return [json.loads(line) for line in stream]

        folder = archive.path / "instances" / harness
        resources = folder / "resources"
        events = {e["event_id"]: e for e in rows(folder / "trace/events.jsonl")}
        for event in events.values():
            if event["source"] in ("runner", "harness_plugin"):
                self.assertGreater(event["process_rss_start_bytes"], 0)
                self.assertGreater(event["process_rss_end_bytes"], 0)
                self.assertTrue(all(n >= 0 for n in event["process_delta"].values()))
        snapshots = {s["snapshot_id"]: s["snapshot"] for s in rows(resources / "tool-snapshots.jsonl")}
        periodic = rows(resources / "container-samples.jsonl")
        receipt = json.loads((resources / "sampler-receipt.json").read_bytes())
        self.assertEqual(len(periodic), receipt["samples"])
        result = info["result"]
        report = result["coverage"]["collection"]
        self.assertEqual(report["profile"], "standard")
        self.assertEqual(report["missing"], [])
        self.assertNotIn("sources", report)
        self.assertIn(result["coverage"]["runner_daemon_kernel"], {"same_boot", "different_boot", "unknown"})
        report = {**report, "sources": {r["source"]: r for r in rows(archive.path/"collector.jsonl")}}
        system = rows(archive.path / "system.jsonl")
        self.assertTrue(all(s["run_id"] == archive.run_id and s["memory_bytes"]["MemTotal"] > 0 for s in system))
        self.assertTrue(all(s["runner_process"]["rss_bytes"] > 0 for s in system))
        self.assertTrue(any(s.get("docker_events_process") for s in system))
        self.assertEqual(len(system), report["sources"]["system"]["samples"])
        for source in ("host", "system", "container"):
            self.assertGreaterEqual(report["sources"][source]["coverage"], .95)
        self.assertTrue(all(c["tool_definition_bytes"] > 2 for c in rows(folder / "trace/context-snapshots.jsonl")))
        requests = rows(folder / "trace/model-requests.jsonl")
        if harness == "pi":
            self.assertTrue(all(r["first_content_ns"] > 0 for r in requests))
        else:
            self.assertTrue(all(r["first_content_ns"] is None for r in requests))
        end = result["timing"]["end_utc_ns"]
        self.assertEqual(sum(s["t_utc_ns"] <= end for s in periodic), result["coverage"]["measurement_sample_count"])
        utc = datetime.fromisoformat(info["manifest"]["clock_anchor"]["utc"])
        anchor = int(utc.timestamp()) * 10**9 + utc.microsecond * 1000
        for call in rows(folder / "trace/tool-calls.jsonl"):
            event = events[call["event_id"]]
            points = [snapshots[call[side + "_snapshot_id"]] for side in ("before", "after")]
            self.assertLessEqual(points[0]["t_mono_ns"], points[1]["t_mono_ns"])
            cpu = []
            for point in points:
                files = point["files"]
                self.assertGreater(int(files["memory.current"]["text"]), 0)
                counters = dict(line.split() for line in files["cpu.stat"]["text"].splitlines())
                cpu.append(int(counters["usage_usec"]))
            self.assertLessEqual(cpu[0], cpu[1])
            lines = [n for n, sample in enumerate(periodic, 1)
                     if event["start_mono_ns"] <= sample["t_utc_ns"] - anchor <= event["end_mono_ns"]]
            self.assertEqual(call["periodic_sample_lines"], lines)

    def check_replay(self, data, original):
        # The fixture has shut down. Use the public CLI without any SDK configuration.
        proc = subprocess.run([sys.executable, "-m", "agent_runtime_toolkits", "--data-root", data,
                               "replay-tools", original.reference], text=True, capture_output=True, timeout=360)
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:] + proc.stdout[-500:])
        replay = RunArchive.open(data, json.loads(proc.stdout)["reference"])
        replay.verify()
        info = replay.inspect()
        self.assertEqual(info["result"]["submission_status"], "saved")
        for name in original._manifest()["artifacts"]:
            if name.startswith("submission/"):
                self.assertEqual(replay._file(name).read_bytes(), original._file(name).read_bytes())
        self.assertEqual(info["result"]["replay_status"], "matched")
        self.assertEqual(info["result"]["collection_status"], "complete")
        trace = info["result"]["coverage"]["trace"]
        self.assertEqual(trace["model_request_count"], 0)
        self.assertEqual(trace["context_snapshot_count"], 0)
        receipt = replay._read_json("instances/tool-worker/native/tool-receipt.json")
        self.assertEqual(receipt["source"], original.reference)
        self.assertEqual(receipt["upstream_requests"], 0)
        self.assertEqual(receipt["matched_calls"], trace["tool_execution_count"])
        self.assertEqual(receipt["executions"], trace["docker_exec_matched"])
        self.assertEqual(receipt["executions"], original.inspect()["result"]["coverage"]["trace"]["docker_exec_count"])
        print(replay.reference, receipt, flush=True)
        if os.getenv("ART_TEST_3X2_SCORE") == "1":
            result = subprocess.run([sys.executable, ROOT / "scoring/score.py", replay.path],
                                    capture_output=True, text=True, timeout=600)
            print(result.stdout, flush=True)
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
            self.assertEqual(json.loads(result.stdout)["status"], "passed")

    def test_six_cells(self):
        with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Response) as server:
            root = Path(tmp)
            matrix = local_matrix(root, server.server_port)
            data = Path(os.environ.get("ART_TEST_3X2_OUTPUT", root / "runs")).resolve()
            batch = load_batch(matrix)
            self.assertEqual(len(batch.tasks), 6)
            self.assertFalse([row for row in batch.plan["cells"] if "load_error" in row])
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1"):
                    summary, code = run_batch(batch, data, ROOT, "")
            finally:
                server.shutdown()
                thread.join()
            print(summary, flush=True)
            directory = Path(summary["path"])
            rows = [json.loads(line) for line in (directory / "attempts.jsonl").read_text().splitlines()]
            self.assertEqual(len(rows), 6)
            for row in rows:
                with self.subTest(harness=row["harness"], dataset=row["dataset"]):
                    self.assertEqual(row["status"], "completed", row)
                    archive = RunArchive.open(data, row["reference"])
                    archive.verify()
                    info = archive.inspect()
                    result = info["result"]
                    self.assertTrue(result["released"])
                    self.assertEqual(result["collection_status"], "complete", result)
                    self.assertEqual(result["validation_status"], "not_run")
                    self.assertNotIn("submission_sha256", info["manifest"])
                    self.assertEqual(result["submission_status"], "saved")
                    trace = result["coverage"]["trace"]
                    self.assertTrue(trace["tool_replay"]["eligible"], trace["tool_replay"])
                    self.assertEqual(trace["field_quality"]["request"]["fields"]["prompt_tokens"]["valid"], 2)
                    self.assertTrue(any(w["phase"] == "launch_to_release" and w["sampled_tree"]["complete_points"]
                                        for w in trace["memory_windows"]))
                    self.assertEqual(trace["context_snapshot_count"], 2)
                    self.assertEqual(trace["model_request_count"], 2)
                    self.assertGreater(trace["host_full_memory_observations"], 0)
                    self.assertGreater(trace["tool_execution_count"], 0)
                    self.assertEqual(trace["tool_snapshot_pairs"], trace["tool_execution_count"])
                    multi = row["harness"] == "pi" and row["dataset"] == "swe-bench-lite"
                    self.assertEqual(trace["docker_exec_matched"], trace["tool_execution_count"] + int(multi))
                    self.assertEqual(trace["docker_exec_count"], trace["docker_exec_matched"])
                    if multi:
                        calls = archive.path / "instances/pi/trace/tool-calls.jsonl"
                        self.assertEqual(len(json.loads(calls.read_text().splitlines()[-1])["docker_exec_ids"]), 2)
                    self.assertEqual(trace["open_intervals"], 0)
                    self.assertGreater(result["coverage"]["measurement_sample_count"], 0)
                    self.check_samples(archive, row["harness"], info)
                    timing = result["timing"]
                    self.assertLess(timing["launch_mono_ns"], timing["release_mono_ns"])
                    self.assertLess(timing["release_mono_ns"], timing["end_mono_ns"])
                    self.assertIn(row["harness_exit_status"], ("Submitted", "Completed"))
                    for name in info["manifest"]["artifacts"]:
                        self.assertNotIn(DUMMY.encode(), (archive.path / name).read_bytes(), name)
                    if row["dataset"] == "swe-bench-lite":
                        diff = (archive.path / "submission/model.patch").read_text()
                        self.assertIn("fixture-untracked.txt", diff)
                        self.assertIn("fixture-new.txt", diff)
            self.assertEqual(code, 0)
            for row in rows:
                with self.subTest(replay=row["reference"]):
                    self.check_replay(data, RunArchive.open(data, row["reference"]))
            if os.getenv("ART_TEST_3X2_SCORE") == "1":
                proc = subprocess.run([sys.executable, ROOT / "scoring/score.py", directory],
                                      text=True, stdout=subprocess.PIPE, timeout=2400)
                print(proc.stdout, flush=True)
                scores = [json.loads(line) for line in proc.stdout.splitlines()]
                self.assertEqual([s["status"] for s in scores], ["passed"] * 6)
                self.assertEqual(proc.returncode, 0)
                for row, score in zip(rows, scores, strict=True):
                    archive = RunArchive.open(data, row["reference"])
                    archive.verify()
                    source = data / "scores" / row["reference"] / score["score_id"] / "source.json"
                    self.assertEqual(json.loads(source.read_bytes()), {"reference": row["reference"]})
