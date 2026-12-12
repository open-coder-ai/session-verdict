"""PR 11 security S5 and the PATH rule: a re-run leaves nothing behind in any session, and PATH has no relative entry."""
import os
import sys
import time
from pathlib import Path

import pytest

from session_verdict import rerun
from session_verdict.rerun import run_step
from session_verdict.setting import Step

PY = sys.executable


def alive_with(arg: str) -> list[int]:
    """Pids of live (not zombie) processes whose command line holds arg."""
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            argv = Path(f"/proc/{entry}/cmdline").read_bytes().split(b"\0")
            state = Path(f"/proc/{entry}/stat").read_bytes().rsplit(b")", 1)[1].split()[0]
        except OSError:
            continue
        if arg.encode() in argv and state != b"Z":
            found.append(int(entry))
    return found


def run_and_find(tmp_path, argv, marker):
    """Run argv as a step, wait a moment, and return the survivors carrying marker; kill them afterwards."""
    wd, rr = tmp_path / "wd", tmp_path / "run"
    wd.mkdir()
    rr.mkdir()
    raw = run_step(Step("t", argv, 20), wd, rr)
    time.sleep(0.3)
    left = alive_with(marker)
    for pid in left:
        os.kill(pid, 9)
    return raw, left


@pytest.mark.skipif(not os.path.isdir("/proc") or not os.path.exists("/usr/bin/setsid"), reason="needs /proc and setsid")
def test_env_i_setsid_child_does_not_survive(tmp_path):
    marker = "61.4821"
    raw, left = run_and_find(tmp_path, ("env", "-i", "/usr/bin/setsid", "/bin/sleep", marker), marker)
    assert left == [] and not raw.timed_out


@pytest.mark.skipif(not os.path.isdir("/proc") or not os.path.exists("/usr/bin/setsid"), reason="needs /proc and setsid")
def test_setsid_child_of_a_script_does_not_survive_a_timeout(tmp_path):
    marker = "62.5933"
    script = (
        "import subprocess, time\n"
        f"subprocess.Popen(['env', '-i', '/usr/bin/setsid', '/bin/sleep', '{marker}'])\n"
        "time.sleep(60)\n"
    )
    wd, rr = tmp_path / "wd", tmp_path / "run"
    wd.mkdir()
    rr.mkdir()
    raw = run_step(Step("t", (PY, "-c", script), 2), wd, rr)
    time.sleep(0.3)
    left = alive_with(marker)
    for pid in left:
        os.kill(pid, 9)
    assert raw.timed_out and left == []


def test_the_subreaper_flag_is_put_back_after_a_step(tmp_path):
    before = rerun._subreaper(False)
    if before is None:
        pytest.skip("no prctl here")
    rerun._subreaper(before)
    wd, rr = tmp_path / "wd", tmp_path / "run"
    wd.mkdir()
    rr.mkdir()
    run_step(Step("t", (PY, "-c", "pass"), 20), wd, rr)
    assert rerun._subreaper(before) == before


def test_empty_and_relative_path_entries_are_dropped(tmp_path, monkeypatch):
    usr, bin_ = os.path.abspath("/usr/bin"), os.path.abspath("/bin")  # absolute entries on any platform
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "bin", usr, "../x", bin_]))
    env = rerun._env(tmp_path)
    assert env["PATH"] == usr + os.pathsep + bin_


def test_a_path_of_only_relative_entries_falls_back_to_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "bin"]))
    assert rerun._env(tmp_path)["PATH"] == os.defpath


def test_a_repo_shim_on_a_relative_path_does_not_run(tmp_path, monkeypatch):
    shim = tmp_path / "wd" / "tool"
    shim.parent.mkdir()
    shim.write_text("#!/bin/sh\necho SHIM > shim-ran\n")
    shim.chmod(0o755)
    rr = tmp_path / "run"
    rr.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", os.path.abspath("/usr/bin"), os.path.abspath("/bin")]))
    raw = run_step(Step("t", ("tool",), 20), shim.parent, rr)
    assert raw.exit_code == 127 and not (shim.parent / "shim-ran").exists()
