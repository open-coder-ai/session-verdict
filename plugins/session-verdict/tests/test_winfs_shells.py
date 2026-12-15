"""One state folder for every Windows launch kind: a folder one kind made is the user's own to the other kind.

The owner hooks and skills run from different shells: a native interpreter (the hook) and Git Bash (the skill). A
state folder made by one must not be refused as "not owned by you" when the other reads it. Each test runs a probe
script in each launch kind, makes or reads the folder there, and compares the SIDs each side sees. They run on the
Windows CI job and are skipped elsewhere.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows: the process token and Git Bash")
SRC = Path(__file__).resolve().parent.parent / "src"

# Run in a fresh interpreter of either launch kind. `make` makes the private folder the way the checker does;
# `read` reports who owns it and what this process's token holds; both print one JSON line.
PROBE = '''
import json, subprocess, sys
sys.path.insert(0, sys.argv[1])
from session_verdict import fsops, winfs

verb, path = sys.argv[2], sys.argv[3]
if verb == "make":
    fsops.make_private_dir(path)
fd = fsops.open_dir(path)
try:
    out = {
        "mine": fsops.owned_by_me(fd),
        "owner": winfs.sid_text(winfs.owner_sid(fd)),
        "token_sids": sorted(winfs.sid_text(raw) for raw in winfs._token_sids()),
        "whoami": subprocess.run(["whoami", "/groups", "/fo", "csv", "/nh"], capture_output=True, text=True,
                                 check=False).stdout.count("S-1-5-32-544"),
    }
finally:
    winfs.release()
print(json.dumps(out))
'''


def git_bash() -> str:
    """The Git Bash of the git on PATH (not the WSL launcher that may come first on PATH)."""
    git = shutil.which("git")
    assert git, "git is not on PATH"
    root = Path(git).resolve().parent.parent
    for candidate in (root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"):
        if candidate.is_file():
            return str(candidate)
    pytest.fail(f"no Git Bash next to {git}")


def _posix(path) -> str:
    return str(path).replace("\\", "/")


def launch(kind: str, probe: Path, verb: str, folder: Path) -> dict:
    """Run the probe as a native interpreter ("native") or inside Git Bash ("bash")."""
    args = ["-I", _posix(probe), _posix(SRC), verb, _posix(folder)]
    if kind == "native":
        cmd = [sys.executable, "-I", str(probe), str(SRC), verb, str(folder)]
    else:
        quoted = " ".join(f"'{part}'" for part in (_posix(sys.executable), *args))
        cmd = [git_bash(), "-c", quoted]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False, stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, (kind, verb, proc.stdout, proc.stderr)
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.fixture
def probe(tmp_path):
    path = tmp_path / "probe.py"
    path.write_text(PROBE, encoding="utf-8")
    return path


@windows_only
@pytest.mark.parametrize("maker,reader", [("native", "native"), ("bash", "bash"), ("native", "bash"),
                                          ("bash", "native")])
def test_a_folder_made_in_one_launch_kind_is_the_users_own_in_the_other(maker, reader, probe, tmp_path):
    folder = tmp_path / f"state-{maker}"
    made = launch(maker, probe, "make", folder)
    seen = launch(reader, probe, "read", folder)
    report = {"maker": {maker: made}, "reader": {reader: seen}}
    assert made["mine"] is True, report
    assert seen["mine"] is True, report


# ---- the Administrators owner is accepted only for this user's own folder ---------------------------------------

@pytest.fixture
def winfs():
    from session_verdict import winfs as module

    yield module
    module.release()


@pytest.fixture
def admin_owned(winfs, tmp_path, monkeypatch):
    """A private folder this user made, whose owner is read as Administrators (what an elevated native process leaves
    when the reader's token names the user as default owner); returns the open descriptor and the user's SID."""
    from session_verdict import fsops

    folder = tmp_path / "state"
    fsops.make_private_dir(folder)
    fd = fsops.open_dir(folder)
    user = winfs._token_sid(winfs.TOKEN_USER)
    monkeypatch.setattr(winfs, "owner_sid", lambda _fd: winfs.ADMINISTRATORS)
    monkeypatch.setattr(winfs, "_token_sids", lambda: frozenset({user}))
    yield fd, user
    os.close(fd)


@windows_only
def test_an_administrators_owned_folder_that_grants_this_user_full_control_is_theirs(admin_owned, winfs, monkeypatch):
    fd, _ = admin_owned
    monkeypatch.setattr(winfs, "_token_in_administrators", lambda: True)
    assert winfs.owner_is_me(fd) is True


@windows_only
def test_an_administrators_owned_folder_is_refused_when_the_token_is_not_an_administrator(admin_owned, winfs,
                                                                                        monkeypatch):
    fd, _ = admin_owned
    monkeypatch.setattr(winfs, "_token_in_administrators", lambda: False)
    assert winfs.owner_is_me(fd) is False


@windows_only
def test_an_administrators_owned_folder_that_grants_another_sid_is_refused(admin_owned, winfs, monkeypatch):
    """Another administrator's folder: owned by Administrators too, but its access list names that user, not this one."""
    fd, _ = admin_owned
    other = bytes([1, 5, 0, 0, 0, 0, 0, 5]) + b"".join(n.to_bytes(4, "little") for n in (21, 1, 2, 3, 1001))
    monkeypatch.setattr(winfs, "_token_in_administrators", lambda: True)
    monkeypatch.setattr(winfs, "_token_sids", lambda: frozenset({other}))
    assert winfs.owner_is_me(fd) is False


@windows_only
def test_the_token_group_reader_runs_on_this_machine(winfs):
    assert winfs._token_in_administrators() in (True, False)


@windows_only
def test_an_administrators_owned_folder_is_not_the_users_when_only_a_well_known_sid_is_claimed(admin_owned, winfs,
                                                                                            monkeypatch):
    """SYSTEM has full control of nearly every folder, so a token claiming only SYSTEM must not make one its own."""
    fd, _ = admin_owned
    system = bytes([1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0])
    monkeypatch.setattr(winfs, "_token_in_administrators", lambda: True)
    monkeypatch.setattr(winfs, "_token_sids", lambda: frozenset({system}))
    assert winfs.owner_is_me(fd) is False
