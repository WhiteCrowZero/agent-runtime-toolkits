import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.archive.store import ArchiveError, RunArchive
from agent_runtime_toolkits.config import ConfigError, load_config
from agent_runtime_toolkits.runner import run_smoke


CALIBRATION_CONFIG = Path(__file__).resolve().parents[1] / "configs" / "calibration" / "cpu.toml"


class ConfigTests(unittest.TestCase):
    def test_example_config(self) -> None:
        config = load_config(CALIBRATION_CONFIG)
        self.assertEqual(config.instances[0].harness, "calibration")
        self.assertEqual(config.resources.cpu_millis, 1000)

    def test_unknown_fields_and_boolean_integer_are_rejected(self) -> None:
        valid = CALIBRATION_CONFIG.read_text(encoding="utf-8")
        bad_configs = (
            "unexpected = 1\n" + valid,
            valid.replace("cpu_millis = 1000", "cpu_millis = true"),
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

    def test_verify_ignores_missing_legacy_sample_copies(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            smoke = run_smoke(root)
            archive = RunArchive.open(root, smoke["reference"])
            manifest_path = archive.path / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["artifacts"].extend((
                "instances/mini-swe-agent/resource-samples.jsonl",
                "instances/mini-swe-agent/resource-samples.raw.jsonl",
            ))
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            self.assertEqual(archive.verify(), 7)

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
