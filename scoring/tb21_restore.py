"""Container-only entrypoint. Restore docker cp archives, then run the original tests."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import traceback


def restore(source: str, target: Path):
    # Extract into an empty directory, never on top of files from a task image.
    with tempfile.TemporaryDirectory() as staging:
        with tarfile.open(source, "r:") as archive:
            archive.extractall(staging, filter="data")
        root = Path(staging) / target.name
        if root.is_symlink() or not root.is_dir() or len(os.listdir(staging)) != 1:
            raise ValueError(f"Expected one {target.name}/ tree in {source}")
        if target.exists():
            shutil.rmtree(target)
        root.rename(target)


def main(task: str):
    app = Path("/app")
    restore("/app.tar", app)
    os.chdir(app)
    if task == "build-pmars":
        # Drop the image's pmars. The installed binary must come from the submission.
        restore("/local-bin.tar", Path("/tmp/bin"))
        binary = Path("/usr/local/bin/pmars")
        binary.unlink()
        if Path("/tmp/bin/pmars").exists():
            shutil.copy2("/tmp/bin/pmars", binary)
    if task in {"build-cython-ext", "headless-terminal"}:
        restore("/site-packages.tar", Path("/usr/local/lib/python3.13/site-packages"))
    if task == "cancel-async-tasks":
        Path("test.py").unlink(missing_ok=True)
        shutil.copyfile("/tests/test.py", "test.py")
    if task == "large-scale-text-editing":
        for csv in app.glob("*.csv"):
            csv.unlink()
        subprocess.run([sys.executable, "-I", "/tests/gen_large_csv.py", "input"], check=True)
    os.execv(sys.executable, [sys.executable, "-IB", "-m", "pytest", "-p", "no:cacheprovider",
                              "--noconftest", "-c", "/dev/null", "--rootdir=/tests", "--ctrf", "/ctrf.json",
                              "/tests/test_outputs.py", "-rA"])


if __name__ == "__main__":
    if not Path("/.dockerenv").exists():
        raise SystemExit("This script only runs inside the disposable grader container")
    try:
        main(sys.argv[1])
    except Exception:
        traceback.print_exc()
        raise SystemExit(2)
