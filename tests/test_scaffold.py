import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.config import ConfigError, load_config
from agent_runtime_toolkits.runner import run_smoke


CALIBRATION_CONFIG = """\
schema_version = 1
experiment_id = "test"
task_id = "cpu-fixed"
mode = "local"
timeout_s = 30
collection = { profile = "basic", interval_ms = 200, content = "metadata" }
resources = { cpu_millis = 1000, memory_mib = 256, swap_mib = 0, pids_max = 128 }
instances = [{ id = "workload", harness = "calibration" }]
"""


class ConfigTests(unittest.TestCase):
    def test_calibration_config(self) -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "test.toml"
            path.write_text(CALIBRATION_CONFIG, encoding="utf-8")
            config = load_config(path)
        self.assertEqual(config.instances[0].harness, "calibration")
        self.assertEqual(config.resources.cpu_millis, 1000)

    def test_unknown_fields_and_boolean_integer_are_rejected(self) -> None:
        bad_configs = (
            "unexpected = 1\n" + CALIBRATION_CONFIG,
            CALIBRATION_CONFIG.replace("cpu_millis = 1000", "cpu_millis = true"),
        )
        with TemporaryDirectory() as temporary:
            config_file = Path(temporary) / "invalid.toml"
            for text in bad_configs:
                with self.subTest(text=text):
                    config_file.write_text(text, encoding="utf-8")
                    with self.assertRaises(ConfigError):
                        load_config(config_file)


class ArchiveTests(unittest.TestCase):
    def test_smoke_archive_can_be_inspected_and_verified(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            smoke = run_smoke(root)
            archive = RunArchive.open(root, smoke["reference"])
            inspection = archive.inspect()
            self.assertEqual(inspection["manifest"]["lifecycle"], "sealed")
            self.assertEqual(inspection["result"]["validation_status"], "passed")
            self.assertFalse(inspection["result"]["flags"]["measurement_eligible"])
            self.assertEqual(archive.verify(), 7)
            self.assertFalse((archive.path / "checksums.sha256").exists())

            (archive.path / "result.json").write_text("{}", encoding="utf-8")
            self.assertEqual(archive.verify(), 7)

    def test_failed_payload_still_seals(self) -> None:
        process = CompletedProcess(("payload",), 0, stdout=b"unexpected", stderr=b"")
        with TemporaryDirectory() as temporary, patch(
            "agent_runtime_toolkits.runner.run_smoke_process", return_value=process,
        ):
            root = Path(temporary)
            smoke = run_smoke(root)
            self.assertEqual(smoke["result"]["validation_status"], "failed")
            self.assertEqual(RunArchive.open(root, smoke["reference"]).verify(), 7)

    def test_verify_requires_every_declared_artifact(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            smoke = run_smoke(root)
            archive = RunArchive.open(root, smoke["reference"])
            manifest_path = archive.path / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["artifacts"].extend((
                "instances/pi/resource-samples.jsonl",
                "instances/pi/resource-samples.raw.jsonl",
            ))
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(ArchiveError, "missing"):
                archive.verify()

    def test_partial_archive_and_invalid_reference(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = RunArchive.create(root, "partial", [])
            self.assertIsNone(archive.inspect()["result"])
            with self.assertRaisesRegex(ArchiveError, "not sealed"):
                archive.verify()
            with self.assertRaises(ConfigError):
                RunArchive.open(root, "../outside")

    def test_manifest_path_must_stay_inside_run(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            smoke = run_smoke(root)
            archive = RunArchive.open(root, smoke["reference"])
            manifest_path = archive.path / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["artifacts"].append("../outside")
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ArchiveError, "Invalid relative archive path"):
                archive.verify()
