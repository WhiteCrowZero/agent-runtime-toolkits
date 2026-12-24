import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.edge import sandbox
from agent_runtime_toolkits.edge.runner import environment
from agent_runtime_toolkits.remote.client import failure_code


class HarnessIsolation(unittest.TestCase):
    def test_missing_or_unusable_sandbox_is_fatal(self):
        with patch.object(shutil, "which", return_value=None), self.assertRaises(ConfigError):
            sandbox.preflight()
        with patch.object(shutil, "which", return_value="/bin/false"), self.assertRaises(ConfigError):
            sandbox.preflight()

    def test_external_failure_code_is_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "external").write_text("agent_run")
            (home / "failure.code").symlink_to(home / "external")
            self.assertIsNone(failure_code(home))

    @unittest.skipUnless(shutil.which("bwrap"), "Requires Linux bubblewrap")
    def test_native_children_can_only_write_private_files(self):
        sandbox.preflight()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk, home = root / "sdk", root / "spool/home"
            home.mkdir(parents=True)
            sdk.mkdir()
            (sdk / "module").write_text("runtime")
            (sdk / ".git").mkdir()
            (sdk / ".git/config").write_text("private")
            external = [root / "workloads", root / "key", home.parent / "detail.raw"]
            for path in external:
                path.write_text("private")
            (home / "link").symlink_to(external[0])
            (sdk / "link").symlink_to(external[1])
            env = environment(home)
            cmd = ["/bin/sh", "-ec", """
                test "$(cat "$1/module")" = runtime
                ! touch "$1/new" || exit 1
                shift
                for f do test ! -e "$f"; done
                mkdir -p .artifacts && echo result > .artifacts/spill
                /bin/sh -c 'test "$(cat .artifacts/spill)" = result'
                echo private > /tmp/art-test
            """, "test", sdk, *external, home / "link", sdk / "link", sdk / ".git/config", f"/proc/{os.getpid()}/root{external[0]}"]
            subprocess.run(sandbox.confined(cmd, sdk, home, env, home), env=env, check=True, capture_output=True)
            self.assertEqual((home / ".artifacts/spill").read_text(), "result\n")
            self.assertFalse((sdk / "new").exists())
