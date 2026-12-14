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
    lines = {ln for ln in SKILL.read_text(encoding="utf-8").splitlines() if ln.startswith('case "$(uname -s)"')}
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


@pytest.mark.skipif(os.name == "nt", reason="the choice line is a POSIX shell line; Git Bash runs it on Windows")
def test_git_bash_with_a_py_launcher_chooses_py_3(tmp_path):
    uname = _fake(tmp_path / "uname", "uname", "echo MINGW64_NT-10.0-19045\n")
    py = _fake(tmp_path / "py", "py", "exit 0\n")
    assert _choose([str(uname), str(py)]) == "py -3"


@pytest.mark.skipif(os.name == "nt", reason="the choice line is a POSIX shell line; Git Bash runs it on Windows")
def test_git_bash_without_a_py_launcher_chooses_python(tmp_path):
    uname = _fake(tmp_path / "uname", "uname", "echo MINGW64_NT-10.0-19045\n")
    assert _choose([str(uname)]) == "python"


@pytest.mark.skipif(os.name == "nt", reason="the choice line is a POSIX shell line; Git Bash runs it on Windows")
def test_the_real_uname_chooses_python3_on_posix():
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
