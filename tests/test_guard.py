"""A test must never reach a real database. One did, from a file outside tests/."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REAL = "postgresql://ourtally:ourtally@127.0.0.1:55432/ourtally"


@pytest.mark.parametrize("module", ["app.db", "app.jobs"])
@pytest.mark.parametrize("name", ["ourtally", "test_guard"])
def test_a_test_file_anywhere_cannot_reach_a_real_database(tmp_path: Path, module: str, name: str) -> None:
    stray = tmp_path / "test_stray.py"
    stray.write_text(f"import {module}\n\ndef test_nothing(): pass\n")  # it only imports, and never connects
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_DB", "PYTEST_VERSION")} | {
        "DATABASE_URL": REAL.replace("/ourtally", f"/{name}"), "PYTHONPATH": str(Path.cwd())}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(stray)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=60, check=False)
    assert (done.returncode == 0) is (name == "test_guard"), done.stdout
    assert ("Tests may only use a database" in done.stdout) is (name == "ourtally")


def test_a_program_started_by_a_test_cannot_either() -> None:
    done = subprocess.run([sys.executable, "-c", "import app.db"], env=os.environ | {"DATABASE_URL": REAL}, capture_output=True,
                          text=True, timeout=60, check=False)
    assert done.returncode != 0 and "Tests may only use a database" in done.stderr
