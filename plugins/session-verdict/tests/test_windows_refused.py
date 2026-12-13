"""On Windows (os.name == "nt") scripts/session-verdict needs ctypes and msvcrt; a Python without them stops before POSIX-only code."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parent.parent / "scripts" / "session-verdict"
LINE = "session-verdict: this Python has no ctypes or msvcrt, which Windows needs\n"
POSIX_ONLY = {"resource", "fcntl", "termios", "pwd", "grp"}

# pathlib picks its flavour from os.name when a Path is made, so the runner makes the fake only after loading it.
# mode "with" fakes ctypes and msvcrt so the guard lets the program through; mode "none" makes msvcrt unimportable.
RUNNER = """
import os, runpy, sys, types
import pathlib  # noqa: F401
mode, bin_path, *argv = sys.argv[1:]
before = set(sys.modules)
if mode == "with":
    sys.modules["ctypes"] = types.ModuleType("ctypes")
    sys.modules["msvcrt"] = types.ModuleType("msvcrt")
    # a faked nt makes pathlib pick WindowsPath for Path(); use this host's own class (PosixPath on POSIX,
    # WindowsPath on Windows, where this line changes nothing)
    pathlib.Path = pathlib.WindowsPath = type(pathlib.Path())
    # the real CLI needs the Windows stdlib (subprocess imports _winapi), so only the guard is run: the CLI is a stub
    sys.modules["session_verdict"] = types.ModuleType("session_verdict")
    cli = types.ModuleType("session_verdict.cli")
    cli.main = lambda: 0
    sys.modules["session_verdict.cli"] = cli
else:
    sys.modules["msvcrt"] = None  # import msvcrt now raises ImportError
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


def run_as_windows(mode, *argv):
    proc = subprocess.run(
        [sys.executable, "-I", "-c", RUNNER, mode, str(BIN), *argv],
        capture_output=True, text=True, timeout=60, check=False,
    )
    err, _, loaded = proc.stderr.rpartition("LOADED:")
    code = proc.stdout.rsplit("CODE:", 1)[-1].strip()
    return code, proc.stdout.rsplit("CODE:", 1)[0], err, loaded.strip()


@pytest.mark.parametrize("argv", [["check", "--help"], ["list", "--help"], ["record-base"]])
def test_with_ctypes_and_msvcrt_the_guard_lets_the_command_through(argv):
    code, _out, err, _loaded = run_as_windows("with", *argv)
    assert "no ctypes or msvcrt" not in err
    assert "not supported on Windows" not in err
    assert code == "0"  # the stubbed CLI returns 0: the guard did not stop the entry script


@pytest.mark.parametrize("argv", [["check"], ["list"], ["check", "--session", "x"], ["--help"], [], ["nonsense"]])
def test_without_msvcrt_every_command_but_record_base_prints_one_line_and_exits_2(argv):
    code, out, err, loaded = run_as_windows("none", *argv)
    assert code == "2"
    assert out == ""
    assert err == LINE
    assert loaded == ""  # no session_verdict module and no POSIX-only module was imported


def test_without_msvcrt_record_base_is_silent_and_exits_0():
    code, out, err, loaded = run_as_windows("none", "record-base")
    assert code == "0"
    assert out == ""
    assert err == ""
    assert loaded == ""


@pytest.mark.parametrize("argv", [["record-event"], ["record-event", "--agent", "codex_cli"]])
def test_without_msvcrt_record_event_is_silent_and_exits_0(argv):
    code, out, err, loaded = run_as_windows("none", *argv)
    assert code == "0"
    assert out == ""
    assert err == ""
    assert loaded == ""


@pytest.mark.skipif(os.name == "nt", reason="on a real Windows host ctypes and msvcrt are present; the faked-nt tests "
                    "above cover the guard")
def test_not_windows_is_unchanged():
    proc = subprocess.run([sys.executable, str(BIN), "--help"], capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0
    assert "no ctypes or msvcrt" not in proc.stderr
