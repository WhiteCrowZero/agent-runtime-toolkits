import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_runtime_toolkits.adapters.harbor import HarborTrialEvidence, import_harbor
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


class HarborImportTests(unittest.TestCase):
    def test_records_tools_verifier_and_tokens_without_payload_text(self) -> None:
        with TemporaryDirectory() as folder:
            root = Path(folder)
            trial = root / "trial"
            write_json(trial / "result.json", {
                "trial_name": "write-ok__test",
                "task_name": "write-ok",
                "finished_at": "2026-12-06T00:00:01+08:00",
                "verifier_result": {"rewards": {"reward": 1}},
                "config": {"api_key": "do-not-archive"},
            })
            write_json(trial / "agent" / "trajectory.json", {
                "schema_version": "ATIF-v1.6",
                "agent": {"name": "terminus-2", "version": "2.0.0", "model_name": "glm-5.3-flash"},
                "session_id": "local-trial-id",
                "steps": [{
                    "step_id": 1,
                    "source": "agent",
                    "message": "do-not-archive",
                    "timestamp": "2026-12-06T00:00:00+08:00",
                    "tool_calls": [{
                        "tool_call_id": "call-1", "function_name": "terminal",
                        "arguments": {"input": "do-not-archive"},
                    }],
                    "observation": {"results": [{"source_call_id": "call-1", "content": "do-not-archive"}]},
                    "metrics": {"prompt_tokens": 20, "completion_tokens": 5, "cached_tokens": 0},
                }],
                "final_metrics": {"total_prompt_tokens": 20, "total_completion_tokens": 5},
            })
            provider = root / "provider.json"
            write_json(provider, {"attempts": [{
                "request": 1, "status": 200, "output_limit": 64,
                "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
                "headers": {"Authorization": "do-not-archive"},
            }]})
            outcome = import_harbor(trial, root / "runs", experiment_id="harbor-smoke", provider_usage=provider)
            archive = RunArchive.open(root / "runs", outcome["reference"])
            self.assertGreaterEqual(archive.verify(), 8)
            result = outcome["result"]
            self.assertEqual(result["validation_status"], "passed")
            self.assertEqual(result["summary"]["tool_calls"], 1)
            self.assertEqual(result["summary"]["tool_observations"], 1)
            self.assertEqual(result["summary"]["atif_final_tokens"]["prompt_tokens"], 20)
            self.assertEqual(result["coverage"]["runtime_samples"], "unavailable")
            self.assertFalse(result["flags"]["measurement_eligible"])
            for path in archive.path.rglob("*"):
                if path.is_file():
                    self.assertNotIn(b"do-not-archive", path.read_bytes())

    def test_preserves_failed_trial_without_trajectory(self) -> None:
        with TemporaryDirectory() as folder:
            root = Path(folder)
            write_json(root / "result.json", {
                "trial_name": "failed-trial",
                "exception_info": {"exception_type": "EnvironmentError", "exception_message": "private"},
            })
            outcome = import_harbor(root, root / "runs", experiment_id="harbor-smoke")
            result = outcome["result"]
            self.assertEqual(result["execution_status"], "exited_error")
            self.assertEqual(result["validation_status"], "not_run")
            self.assertEqual(result["coverage"]["trace"], "unavailable")
            self.assertEqual(result["errors"], ["EnvironmentError"])

    def test_retains_unknown_native_event_for_public_live_trial(self) -> None:
        with TemporaryDirectory() as folder:
            root = Path(folder)
            trial = root / "trial"
            write_json(trial / "result.json", {"trial_name": "write-ok__native"})
            write_json(trial / "agent" / "trajectory.json", {"agent": {"name": "pi"}, "steps": []})
            native = b'{"type":"future_agent_event","custom_field":"retained"}\n'
            evidence = HarborTrialEvidence(
                config={"mode": "ollama_live_smoke", "harness": "pi"}, inputs={"agent": "pi"},
                receipt=None, files={"harbor/agent/pi.txt": native},
            )
            outcome = import_harbor(trial, root, experiment_id="native-test", replay_evidence=evidence)
            archive = RunArchive.open(root, outcome["reference"])
            self.assertGreater(archive.verify(), 8)
            self.assertEqual(outcome["result"]["replay_status"], "not_applicable")
            self.assertEqual((archive.path / "harbor/agent/pi.txt").read_bytes(), native)
            self.assertTrue((archive.path / "instances/harbor-agent/native-atif.json").is_file())

    def test_rejects_job_directory_instead_of_archiving_it_as_trial(self) -> None:
        with TemporaryDirectory() as folder:
            root = Path(folder)
            write_json(root / "result.json", {"job_name": "not-a-trial"})
            with self.assertRaisesRegex(ConfigError, "trial directory"):
                import_harbor(root, root / "runs", experiment_id="harbor-smoke")
