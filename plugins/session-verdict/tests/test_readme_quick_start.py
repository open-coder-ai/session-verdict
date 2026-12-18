"""The README quick start is run as written, so the docs cannot drift from the tool or the test helpers."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent.parent
README = ROOT / "docs" / "reference.md"  # the quick start moved there (SV-DISTRIBUTION)
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(os.name == "nt" or not BASH, reason="the quick start is a POSIX shell script")


def quick_start_block():
    text = README.read_text(encoding="utf-8")
    section = text.split("\n## Quick start\n", 1)[1].split("\n## ", 1)[0]
    blocks = re.findall(r"^```[a-z]*\n(.*?)^```", section, re.DOTALL | re.MULTILINE)
    assert blocks, "the quick start has no fenced command block"
    return blocks[0]


def test_the_block_names_the_commands_the_readme_promises():
    block = quick_start_block()
    assert "plugins/session-verdict/scripts/session-verdict check" in block and "--base" in block


def test_the_quick_start_runs_as_written_and_ends_in_done(tmp_path):
    pytest.importorskip("pytest")
    # the block says python3 and python -m pytest; put the interpreter running this test first on PATH under both names
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("python3", "python"):
        (bindir / name).symlink_to(sys.executable)
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SESSION_ID", "TMPDIR")}
    env.update(PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}", TMPDIR=str(tmp_path), HOME=str(tmp_path / "home"),
               XDG_STATE_HOME=str(tmp_path / "state"))
    (tmp_path / "home").mkdir()
    done = subprocess.run([BASH, "-c", "set -e\n" + quick_start_block()], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=300, stdin=subprocess.DEVNULL, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Session verdict: Done" in done.stdout, done.stdout + done.stderr
