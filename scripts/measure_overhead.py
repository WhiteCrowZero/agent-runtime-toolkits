"""Run paired local SDK trials with fixed public inputs and a closed upstream during replay."""

import argparse
import json
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.executor import run_task
from agent_runtime_toolkits.planner import plan_single
from agent_runtime_toolkits.replay.chat import ChatSession

ROOT = Path(__file__).resolve().parents[1]
MODES = {
    "off": ("off", 200, False),
    "light100": ("light", 100, False),
    "light200": ("light", 200, False),
    "light1000": ("light", 1000, False),
    "basic": ("basic", 200, False),
    "standard200": ("standard", 200, True),
    "standard500": ("standard", 500, True),
    "no_plugin": ("standard", 200, False),
    "diagnostic": ("diagnostic", 50, True),
}
TASKS = {
    "touch": (
        "Touch 16 MiB for one second and write OK to RESULT.txt.",
        """python -c 'import time; data = bytearray(16777216); time.sleep(1)' && printf OK > RESULT.txt""",
    ),
    "heldout": (
        "Write and verify the sum of 0 through 999 in RESULT.txt.",
        """python -c 'print(sum(range(1000)),end="")' > RESULT.txt && cat RESULT.txt""",
    ),
}


class FixedModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        first = not any(m["role"] == "assistant" for m in req["messages"])
        shell = any(t["function"]["name"] == "shell" for t in req["tools"])
        tool = "shell" if shell else "bash"
        args = {"command": self.server.command}
        if not first:
            tool = "finish" if shell else "bash"
            args = {"message": "Done"} if shell else {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"}
        call = dict(
            id="call-1" if first else "call-2",
            type="function",
            function=dict(name=tool, arguments=json.dumps(args)),
        )
        packet = dict(
            id="fixed-1" if first else "fixed-2",
            model=req["model"],
            usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110),
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if req.get("stream") else "application/json")
        self.end_headers()
        if req.get("stream"):
            delta = {
                "role": "assistant",
                **({"tool_calls": [dict(call, index=0)]} if first else {"content": "Done"}),
            }
            for part, reason in ((delta, None), ({}, "tool_calls" if first else "stop")):
                packet.update(
                    object="chat.completion.chunk", choices=[dict(index=0, delta=part, finish_reason=reason)]
                )
                self.wfile.write(("data: " + json.dumps(packet) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            packet.update(
                object="chat.completion",
                choices=[
                    dict(
                        index=0,
                        finish_reason="tool_calls",
                        message=dict(role="assistant", content=None, tool_calls=[call]),
                    )
                ],
            )
            self.wfile.write(json.dumps(packet).encode())


def fixture(root, harness, case, data):
    prompt, command = TASKS[case]
    cfg = root / "configs/harnesses" / (harness + ".toml")
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        (ROOT / "configs/harnesses" / cfg.name)
        .read_text()
        .replace("../../../harnesses", str(ROOT.parent / "harnesses"))
    )
    with HTTPServer(("127.0.0.1", 0), FixedModel) as server:
        server.command = command
        (root / ".env").write_text(
            "MODEL_API_KEY_ENV=TEST_KEY\nTEST_KEY=offline-fixed-local-only\n"
            f"MODEL_PROTOCOL=openai\nMODEL_BASE_URL=http://127.0.0.1:{server.server_port}/v1\nMODEL_NAME=local/fixture\n"
        )
        task = plan_single(
            cfg, task=prompt, expected_file="RESULT.txt", expected_content="OK" if case == "touch" else "499500"
        )
        task = replace(task, config=replace(task.config, experiment_id="observer-trials"))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            recording = run_task(task, data, chat=ChatSession("record"))
        finally:
            server.shutdown()
            thread.join()
    ref = recording["reference"]
    print("record", ref, recording["result"]["replay_status"], flush=True)
    if recording["result"]["replay_status"] != "recorded" or recording["result"]["validation_status"] != "passed":
        raise RuntimeError(f"Invalid fixture {ref}")
    return task, ref


def trial(task, data, ref, variant):
    profile, interval, plugin = MODES[variant]
    settings = replace(
        task.config, collection_profile=profile, collection_interval_ms=interval, observe_plugin=plugin
    )
    outcome = run_task(replace(task, config=settings), data, chat=ChatSession("replay", ref))
    archive = RunArchive.open(data, outcome["reference"])
    archive.verify()
    result = outcome["result"]
    good = (
        result["execution_status"] == "completed"
        and result["validation_status"] == "passed"
        and result["collection_status"] == "complete"
        and result["replay_status"] == "matched"
        and not result["errors"]
    )
    print(
        variant,
        archive.reference,
        good,
        result["replay_status"],
        result["coverage"]["trace"]["issues"],
        flush=True,
    )
    return dict(variant=variant, reference=archive.reference, good=good, recording=ref)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", type=Path, default=ROOT / "runs")
    parser.add_argument("--harness", choices=("pi", "mini-swe-agent", "openhands"), default="pi")
    parser.add_argument("--case", choices=TASKS, default="touch")
    parser.add_argument("--variants", nargs="+", choices=MODES, default=list(MODES))
    parser.add_argument("--pairs", type=int, default=5)
    args = parser.parse_args()
    if args.pairs < 0 or len(set(args.variants)) != len(args.variants):
        parser.error("Pairs must be nonnegative and variants must be unique")
    failed = False
    data = args.data_root.resolve()
    path = data / "observer-trials" / "studies" / uuid4().hex
    path.mkdir(parents=True)
    print(path, flush=True)
    with TemporaryDirectory() as folder, (path / "journal.jsonl").open("x") as journal:
        task, ref = fixture(Path(folder), args.harness, args.case, data)
        for n in range(args.pairs + 1):
            for variant in args.variants if n % 2 == 0 else reversed(args.variants):
                row = trial(task, data, ref, variant)
                journal.write(
                    json.dumps(dict(row, pair=n, warmup=n == 0, case=args.case, harness=args.harness)) + "\n"
                )
                journal.flush()
                failed |= not row["good"]
                if n == 0 and not row["good"]:
                    raise RuntimeError("Warmup failed, inspect the archived evidence")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
