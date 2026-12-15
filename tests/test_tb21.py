from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import tomllib
import unittest

from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.harnesses import get_adapter
from agent_runtime_toolkits.harnesses.config import load_harness_config
from agent_runtime_toolkits.harnesses.model import ModelConfig
from agent_runtime_toolkits.runtimes.docker import docker
from agent_runtime_toolkits.tasks import resolve_task

ROOT = Path(__file__).resolve().parents[1]
MODEL = ModelConfig("team/alias", "openai", "https://gateway.example/v1", 1, 2, "env")
CONFIG = load_harness_config(ROOT / "configs/harnesses/mini-swe-agent.toml")
TASK = ROOT / "configs/tasks/tb21.toml"


class TaskTests(unittest.TestCase):
    def test_smoke_custom_and_benchmark_options(self):
        smoke = resolve_task(CONFIG)
        self.assertTrue(smoke.smoke)
        self.assertEqual(resolve_task(CONFIG, task="hello").check_file(ROOT), "not_configured")
        with TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            output = workspace / CONFIG.smoke["expected_file"]
            output.write_text(CONFIG.smoke["expected_content"])
            self.assertEqual(smoke.check_file(workspace), "passed")
            output.write_text("wrong")
            self.assertEqual(smoke.check_file(workspace), "failed")
        for key in ("task", "workspace", "expected_file", "expected_content"):
            with self.subTest(key=key), self.assertRaises(ConfigError):
                resolve_task(CONFIG, task_config=TASK, **{key: "override"})

    def test_task_contract_and_drift(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            data = {
                "task.toml": """[task]
name = "terminal-bench/log-summary-date-ranges"
[environment]
docker_image = "alexgshaw/log-summary-date-ranges:20251031"
cpus = 1
memory_mb = 2048
[agent]
timeout_sec = 900.0
[verifier]
timeout_sec = 900.0
""",
                "instruction.md": "public task",

            }
            spec = f"""\
schema_version = 1
experiment_id = "test"
dataset = "terminal-bench-2.1"
task_id = "log-summary-date-ranges"
task_dir = "."
image_digest = "sha256:{'1' * 64}"
task_timeout_s = 300
model_step_limit = 12
[sha256]
"""
            for name, content in data.items():
                (root / name).write_text(content)
                spec += f'"{name}" = "{sha256(content.encode()).hexdigest()}"\n'
            path = root / "task-config.toml"
            path.write_text(spec)
            task = resolve_task(CONFIG, task_config=path)
            self.assertFalse(task.smoke)
            self.assertEqual(task.instruction, "public task")
            self.assertEqual(task.config.resources.memory_mib, 2048)
            self.assertEqual(task.config.model_cost_limit, CONFIG.model_cost_limit)
            overlay = get_adapter(CONFIG.harness_id).render_config(
                MODEL, workspace=root, runtime_dir=root, run_id="test",
                config=task.config, container_cwd=task.container_cwd)
            environment = json.loads(overlay)["environment"]
            self.assertEqual(environment["cwd"], "/app")
            self.assertIn("@sha256:", environment["image"])
            self.assertNotIn("--mount", environment["run_args"])
            self.assertEqual(set(task.files), {"instruction.md", "task.toml"})
            self.assertIsNotNone(task.save_submission)
            (root / "instruction.md").write_text("changed")
            with self.assertRaisesRegex(ConfigError, "SHA-256"):
                resolve_task(CONFIG, task_config=path)
            path.write_text(spec.replace("log-summary-date-ranges", "another-task"))
            with self.assertRaises(ConfigError):
                resolve_task(CONFIG, task_config=path)

    @unittest.skipUnless(os.getenv("ART_TEST_TB21_DOCKER") == "1", "requires local TB2.1 files and images")
    def test_real_verifier(self):
        task = resolve_task(CONFIG, task_config=TASK)
        source = TASK.parent / tomllib.loads(TASK.read_text())["dataset_root"] / "terminal-bench-2-1" / task.inputs["task_id"]
        container = docker("run", "-d", "--rm", "--network", "none", "--pull", "never",
                           task.config.environment_image, "sleep", "120")
        self.addCleanup(docker, "rm", "-f", container)
        with TemporaryDirectory() as tmp:
            def grade():
                archive = RunArchive.create(Path(tmp), "test", [])
                archive.transition("preparing")
                archive.write_json("inputs.json", task.inputs)
                archive.write_json("config.resolved.json", {})
                archive.write_json("environment.json", {})
                task.save_submission(container, archive)
                archive.transition("finalizing")
                archive.write_json("result.json", {"submission_status": "saved", "validation_status": "not_run",
                                                   "execution_status": "completed"})
                archive.seal(("config.resolved.json", "environment.json", "inputs.json", "result.json", "submission/summary.csv"))
                before = (archive.path / "manifest.json").read_bytes()
                result = subprocess.run(["python3", ROOT / "scoring/tb21_log_summary.py", archive.path,
                                         "--tests", source / "tests"], capture_output=True, text=True)
                self.assertEqual((archive.path / "manifest.json").read_bytes(), before)
                report = json.loads(result.stdout.splitlines()[-1])
                self.assertEqual(result.returncode, 0 if report["resolved"] else 1, result.stderr)
                return "passed" if report["resolved"] else "failed"

            self.assertEqual(grade(), "failed")
            docker("exec", container, "sh", "-c", "echo wrong > /app/summary.csv")
            self.assertEqual(grade(), "failed")
            # grep and coreutils are already present. Keep the reference solution offline.
            script = (source / "solution/solve.sh").read_text()
            script = "\n".join(line for line in script.splitlines() if not line.startswith("apt-get "))
            subprocess.run(["docker", "exec", "-i", container, "bash"], input=script, text=True,
                           check=True, timeout=60)
            self.assertEqual(grade(), "passed")

    def test_workload_is_shared_and_only_budget_binding_depends_on_harness(self):
        from agent_runtime_toolkits.tasks import bind_task, load_spec, read_task
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "instruction.md").write_text("public prompt")
            (base / "task.toml").write_text(
                '[task]\nname="terminal-bench/fix-git"\n[agent]\ntimeout_sec=90\n[environment]\n'
                'docker_image="fixture:1"\ncpus=2\nmemory_mb=500\n')
            spec = {**load_spec(TASK), "task_dir": ".", "task_id": "fix-git", "image_digest": "sha256:" + "1"*64,
                    "sha256": {p.name: sha256(p.read_bytes()).hexdigest() for p in base.iterdir()}}
            public = read_task(base / "task.toml", spec)
            self.assertFalse(hasattr(public, "config"))
            for filename in ("mini-swe-agent", "openhands", "pi"):
                config = load_harness_config(ROOT / f"configs/harnesses/{filename}.toml")
                task = bind_task(config, spec, public)
                self.assertEqual(task.inputs, public.inputs)
                self.assertEqual(task.container_cwd, "/app/personal-site")
                self.assertEqual(task.config.task_timeout_s, 90)
                self.assertEqual(task.config.resources.memory_mib, 500)
                self.assertEqual(task.config.resources.pids_max, config.resources.pids_max)
                self.assertEqual(task.budget_sources["cpu_millis"], "workload")

    def test_extra_export_for_build_pmars(self):
        from unittest.mock import patch
        from agent_runtime_toolkits.tasks import tb21
        with TemporaryDirectory() as tmp, patch.object(tb21, "export_file") as export:
            archive = RunArchive.create(Path(tmp), "test", [])
            archive.write_json("inputs.json", {"task_id": "build-pmars"})
            tb21.save_submission("a"*64, archive)
            self.assertEqual([c.kwargs["source"] for c in export.call_args_list], ["/app", "/usr/local/bin"])
