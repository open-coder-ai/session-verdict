"""The SKILL.md launcher picks its interpreter (py -3 on Git Bash for Windows, else python3) and scripts/session-verdict runs."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "scripts" / "session-verdict"
SKILL = ROOT / "skills" / "session-verdict" / "SKILL.md"


def _choice_line():
    """The one interpreter-choice line in SKILL.md, read from the file so the test runs the text the agent gets."""
    lines = {ln for ln in SKILL.read_text(encoding="utf-8").splitlines() if ln.startswith("if python3 -c ")}
    assert len(lines) == 1
    return lines.pop()


def _choose(path_dirs):
    """Run the choice line in bash with the given PATH folders; return the sv_py it sets."""
    script = _choice_line() + '\nprintf %s "$sv_py"'
    bash = shutil.which("bash")  # resolved first: the fake PATH below has no bash in it
    proc = subprocess.run([bash, "-c", script], env={"PATH": os.pathsep.join(path_dirs)},
                          capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _fake(folder, name, body):
    folder.mkdir(exist_ok=True)
    exe = folder / name
    exe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    exe.chmod(0o755)
    return folder


POSIX_ONLY = pytest.mark.skipif(os.name == "nt",
                                reason="the choice line is a POSIX shell line; Git Bash runs it on Windows")


@POSIX_ONLY
def test_a_working_python3_is_chosen_first(tmp_path):
    python3 = _fake(tmp_path / "p3", "python3", "exit 0\n")
    py = _fake(tmp_path / "py", "py", "exit 0\n")
    assert _choose([str(python3), str(py)]) == "python3"


@POSIX_ONLY
def test_a_python3_that_fails_is_skipped_for_the_py_launcher(tmp_path):
    """The Windows Store stub: python3 is on the PATH and exits non-zero."""
    python3 = _fake(tmp_path / "p3", "python3", "exit 49\n")
    py = _fake(tmp_path / "py", "py", "exit 0\n")
    assert _choose([str(python3), str(py)]) == "py -3"


@POSIX_ONLY
def test_without_python3_or_py_python_is_chosen(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _choose([str(empty)]) == "python"


@POSIX_ONLY
def test_the_real_path_chooses_python3_on_posix():
    assert _choose(os.environ["PATH"].split(os.pathsep)) == "python3"


@pytest.mark.skipif(os.name != "nt", reason="runs the entry script with the Windows launchers")
def test_the_py_launcher_runs_the_entry_script():
    py = shutil.which("py")
    if py is None:
        pytest.skip("no py launcher on this host")
    proc = subprocess.run([py, "-3", "-I", str(BIN), "--help"], capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0
    assert "usage" in proc.stdout.lower()


@pytest.mark.skipif(os.name != "nt", reason="runs the entry script with the Windows launchers")
def test_sys_executable_runs_the_entry_script():
    proc = subprocess.run([sys.executable, "-I", str(BIN), "--help"], capture_output=True, text=True, timeout=60,
                          check=False)
    assert proc.returncode == 0
    assert "usage" in proc.stdout.lower()
