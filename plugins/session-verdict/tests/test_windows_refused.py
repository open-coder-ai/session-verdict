"""On Windows (os.name == "nt") bin/session-verdict refuses with one line, before importing POSIX-only code."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parent.parent / "bin" / "session-verdict"
LINE = "session-verdict: not supported on Windows yet; use WSL or a cloud session\n"
POSIX_ONLY = {"resource", "fcntl", "termios", "pwd", "grp"}

# pathlib picks its flavour from os.name when a Path is made, so the runner makes the fake only after loading it.
RUNNER = """
import os, runpy, sys
import pathlib  # noqa: F401
bin_path, *argv = sys.argv[1:]
before = set(sys.modules)
os.name = "nt"
sys.argv = [bin_path, *argv]
try:
    runpy.run_path(bin_path, run_name="__main__")
except SystemExit as exc:
    code = exc.code
else:
    code = "returned"
os.name = "posix"
loaded = sorted(m for m in set(sys.modules) - before if m.split(".")[0] in {"session_verdict", POSIX})
sys.stderr.write("LOADED:" + ",".join(loaded) + "\\n")
sys.stdout.write("CODE:" + str(code) + "\\n")
""".replace("POSIX", ", ".join(repr(m) for m in sorted(POSIX_ONLY)))


def run_as_windows(*argv):
    proc = subprocess.run(
        [sys.executable, "-I", "-c", RUNNER, str(BIN), *argv],
        capture_output=True, text=True, timeout=60, check=False,
    )
    err, _, loaded = proc.stderr.rpartition("LOADED:")
    code = proc.stdout.rsplit("CODE:", 1)[-1].strip()
    return code, proc.stdout.rsplit("CODE:", 1)[0], err, loaded.strip()


@pytest.mark.parametrize("argv", [["check"], ["list"], ["check", "--session", "x"], ["--help"], [], ["nonsense"]])
def test_every_command_but_record_base_prints_one_line_and_exits_2(argv):
    code, out, err, loaded = run_as_windows(*argv)
    assert code == "2"
    assert out == ""
    assert err == LINE
    assert loaded == ""  # no session_verdict module and no POSIX-only module was imported


def test_record_base_is_silent_and_exits_0():
    code, out, err, loaded = run_as_windows("record-base")
    assert code == "0"
    assert out == ""
    assert err == ""
    assert loaded == ""


@pytest.mark.skipif(os.name == "nt", reason="on a real Windows host the refusal stands; the faked-nt tests above "
                    "cover it")
def test_not_windows_is_unchanged():
    proc = subprocess.run([sys.executable, str(BIN), "--help"], capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0
    assert "not supported on Windows" not in proc.stderr
