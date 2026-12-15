"""SKILL.md names its interpreter (python3, then py -3, then python) and scripts/session-verdict runs under each."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "scripts" / "session-verdict"
SKILL = ROOT / "skills" / "session-verdict" / "SKILL.md"


def _rule():
    """The interpreter rule of SKILL.md, flattened, read from the file so the test checks the text the agent gets."""
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    start = text.index("- the interpreter:")
    return text[start:text.index("**Quote every path", start)]


def test_the_interpreter_rule_names_python3_then_py_3_then_python_in_that_order():
    rule = _rule()
    assert rule.index("`python3`") < rule.index("`py -3`") < rule.index("`python`")
    assert "the shell said the command was not found" in rule and "needs Python 3.10 or later" in rule


def test_the_skill_commands_start_with_the_literal_python3_so_a_rule_can_match_them():
    commands = [ln.strip() for ln in SKILL.read_text(encoding="utf-8").splitlines()
                if "scripts/session-verdict'" in ln]
    assert len(commands) == 4
    assert all(c.startswith("cd -- '<repo>' && python3 -I '<base>/../../scripts/session-verdict' ") for c in commands)


def test_the_entry_script_starts_under_each_interpreter_name_that_exists_here():
    ran = 0
    for argv in (["python3"], ["python"], ["py", "-3"]):
        exe = shutil.which(argv[0])
        if exe is None:
            continue
        proc = subprocess.run([exe, *argv[1:], "-I", str(BIN), "--help"], capture_output=True, text=True, timeout=60,
                              check=False)
        if proc.returncode != 0 and "Python 3.10" in proc.stderr:
            continue  # an interpreter below the floor stops in one line; the rule moves on to the next name
        assert proc.returncode == 0, (argv, proc.stderr)
        assert "usage" in proc.stdout.lower()
        ran += 1
    assert ran >= 1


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
