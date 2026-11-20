"""The Mac runner script must work under macOS's /bin/bash 3.2 even when an env file is missing."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "morning_brief.sh"


@pytest.mark.skipif(not Path("/bin/bash").exists() or not (SCRIPT.parent.parent / ".venv").exists(),
                    reason="needs /bin/bash and the Mac .venv")
def test_runner_without_shiprocket_env(tmp_path):
    env = {**os.environ, "BRIEF_SHIPROCKET_ENV": str(tmp_path / "missing.env"),
           "BRIEF_SHOPIFY_ENV": str(tmp_path / "missing2.env"), "BRIEF_OUT": str(tmp_path / "out")}
    r = subprocess.run(["/bin/bash", str(SCRIPT), "--help"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "--out" in r.stdout
