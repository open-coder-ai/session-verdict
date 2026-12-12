"""The Windows file layer (winfs, and the Windows branch of fsops) and the hook's stdin reader.

Every test marked `windows_only` runs on windows-latest and is skipped elsewhere: it needs CreateFileW, reparse points,
Job-free NTFS sharing or the process token. Their results are unmeasured until the Windows job runs. Two tests run
everywhere: the reader thread is plain Python over a pipe.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from gitfix import make_repo

from session_verdict import basefile, fsops
from session_verdict.cli import UsageError, _open_state, _open_state_root, _out_dir, _vet_root, main

windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows: CreateFileW, reparse points, the token")
SID = "7b1e5a6f-0000-4000-8000-0000000000e2"
SRC = Path(__file__).resolve().parent.parent / "src"
HOOK = '{"session_id": "' + SID + '", "hook_event_name": "SessionStart", "source": "%s", "cwd": %s}'


@pytest.fixture
def winfs():
    """The module, and every held folder closed afterwards so the temporary folders can be removed."""
    from session_verdict import winfs as module

    yield module
    module.release()


def junction(link: Path, target: Path) -> None:
    """A junction (no privilege needed), made without a shell."""
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


def symlink(link: Path, target: Path, *, folder: bool = False) -> None:
    """A symlink; the one skip is a machine that does not let this user make one (error 1314), said in the reason."""
    try:
        os.symlink(target, link, target_is_directory=folder)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("this user may not create symlinks (SeCreateSymbolicLinkPrivilege)")
        raise


# ---- the hook's stdin reader: runs everywhere ------------------------------------------------------------------

def test_the_reader_thread_returns_what_was_written_once_the_pipe_closes():
    rd, wr = os.pipe()
    os.write(wr, b'{"a": 1}')
    os.close(wr)
    try:
        assert basefile._read_threaded(rd, basefile._Clock(5)) == b'{"a": 1}'
    finally:
        os.close(rd)


def test_the_reader_thread_gives_up_at_the_deadline_on_a_pipe_held_open():
    rd, wr = os.pipe()
    os.write(wr, b'{"session_id": ')
    began = time.monotonic()
    try:
        assert basefile._read_threaded(rd, basefile._Clock(0.5)) is None
        assert time.monotonic() - began < 5
    finally:
        os.close(wr)  # lets the daemon thread end
        time.sleep(0.2)
        os.close(rd)


@windows_only
def test_a_hook_whose_stdin_is_held_open_ends_at_the_deadline_with_nothing_written(tmp_path):
    code = f"import sys; sys.path.insert(0, {str(SRC)!r}); from session_verdict.basefile import run; raise SystemExit(run())"
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")}
    began = time.monotonic()
    proc = subprocess.Popen([sys.executable, "-I", "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env)
    try:
        proc.stdin.write(b'{"session_id": ')
        proc.stdin.flush()
        proc.wait(timeout=30)
        took = time.monotonic() - began
        out, err = proc.stdout.read(), proc.stderr.read()
    finally:
        proc.kill()
        proc.wait()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
    assert (proc.returncode, out, err) == (0, b"", b"")
    assert basefile.SECONDS - 0.5 < took < basefile.SECONDS + 10
    assert not (tmp_path / "state").exists()


# ---- never following a link ------------------------------------------------------------------------------------

@windows_only
def test_open_nofollow_opens_a_plain_folder_and_a_plain_file(tmp_path, winfs):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "f.txt").write_text("x")
    root = fsops.open_dir(tmp_path)
    sub = fsops.open_dir("sub", root)
    f = fsops.open_nofollow("f.txt", os.O_RDONLY, sub)
    assert os.read(f, 5) == b"x"
    assert os.path.normcase(winfs.final_path(sub)) == os.path.normcase(str(tmp_path / "sub"))
    for fd in (f, sub, root):
        os.close(fd)


@windows_only
def test_open_nofollow_refuses_a_symlink(tmp_path, winfs):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "f.txt").write_text("x")
    symlink(tmp_path / "ln", tmp_path / "real", folder=True)
    symlink(tmp_path / "lf.txt", tmp_path / "real" / "f.txt")
    with pytest.raises(OSError):
        fsops.open_dir(tmp_path / "ln")
    with pytest.raises(OSError):
        fsops.open_nofollow(tmp_path / "lf.txt")
    root = fsops.open_dir(tmp_path)
    with pytest.raises(OSError):
        fsops.open_dir("ln", root)
    with pytest.raises(OSError):
        fsops.open_nofollow("lf.txt", os.O_RDONLY, root)
    os.close(root)


@windows_only
def test_open_nofollow_refuses_a_junction(tmp_path, winfs):
    (tmp_path / "real").mkdir()
    junction(tmp_path / "jn", tmp_path / "real")
    assert not os.path.islink(tmp_path / "jn")  # S_ISLNK alone would let it through
    with pytest.raises(OSError):
        fsops.open_dir(tmp_path / "jn")
    root = fsops.open_dir(tmp_path)
    with pytest.raises(OSError):
        fsops.open_dir("jn", root)
    assert fsops.is_link(os.lstat(tmp_path / "jn"))
    os.close(root)


@windows_only
def test_a_folder_swapped_for_a_link_between_two_opens_is_refused_the_second_time(tmp_path, winfs):
    (tmp_path / "other").mkdir()
    (tmp_path / "sub").mkdir()
    root = fsops.open_dir(tmp_path)
    first = fsops.open_dir("sub", root)
    os.close(first)
    winfs.release()  # the first open is finished: nothing holds `sub` now
    os.rmdir(tmp_path / "sub")
    junction(tmp_path / "sub", tmp_path / "other")
    with pytest.raises(OSError):
        fsops.open_dir("sub", root)
    os.close(root)


@windows_only
def test_a_held_folder_cannot_be_renamed_or_removed_while_the_chain_is_open(tmp_path, winfs):
    (tmp_path / "a" / "b").mkdir(parents=True)
    root = fsops.open_dir(tmp_path / "a")
    child = fsops.open_dir("b", root)
    os.close(root)  # the caller lets go of the parent; the child still holds it
    with pytest.raises(OSError):
        os.rename(tmp_path / "a", tmp_path / "moved")
    with pytest.raises(OSError):
        os.rename(tmp_path / "a" / "b", tmp_path / "a" / "c")
    with pytest.raises(OSError):
        os.rmdir(tmp_path / "a" / "b")
    os.close(child)


@windows_only
@pytest.mark.parametrize("name", ["..", ".", "a\\b", "a/b", "a:stream", "nul.", "", "x "])
def test_a_name_that_is_not_one_plain_component_is_refused(tmp_path, winfs, name):
    root = fsops.open_dir(tmp_path)
    with pytest.raises(OSError):
        fsops.open_nofollow(name, os.O_RDONLY, root)
    with pytest.raises(OSError):
        fsops.mkdir_at(name, 0o700, root)
    os.close(root)


@windows_only
@pytest.mark.parametrize("path", ["\\\\.\\NUL", "//./NUL", "NUL", "nul", "CON", "com1", "LPT9", "nul.txt", "sub\\NUL",
                                  "C:\\x\\AUX", "\\\\.\\pipe\\x"])
def test_a_device_path_or_device_name_is_refused_with_a_reason(winfs, path):
    with pytest.raises(OSError, match="device"):
        fsops.open_nofollow(path)
    with pytest.raises(OSError, match="device"):
        winfs.extended(path)


@windows_only
@pytest.mark.parametrize("name", ["NUL", "con", "COM3", "lpt1", "aux.txt"])
def test_a_device_name_below_a_folder_is_refused_with_a_reason(tmp_path, winfs, name):
    root = fsops.open_dir(tmp_path)
    with pytest.raises(OSError, match="device name"):
        fsops.open_nofollow(name, os.O_RDONLY, root)
    with pytest.raises(OSError, match="device name"):
        fsops.create_new(name, 0o600, root)
    os.close(root)


@windows_only
def test_bytes_with_newlines_crlf_and_ctrl_z_are_written_and_read_back_unchanged(tmp_path, winfs):
    data = b"a\nb\r\nc\x1ad\n" * 3
    root = fsops.open_dir(tmp_path)
    fd = fsops.create_new("bin", 0o600, root)
    assert os.write(fd, data) == len(data)
    os.close(fd)
    assert (tmp_path / "bin").read_bytes() == data  # no \n turned into \r\n
    fd = fsops.open_nofollow("bin", os.O_RDONLY, root)
    got = b""
    while chunk := os.read(fd, 4096):
        got += chunk
    os.close(fd)
    assert got == data  # no CRLF folded, no stop at 0x1A
    assert fsops.create_once(root, "once.json", data) is True
    assert (tmp_path / "once.json").read_bytes() == data
    fd = fsops.open_nofollow("app", os.O_WRONLY | os.O_APPEND | os.O_CREAT, root, 0o600)
    os.write(fd, b"x\n")
    os.write(fd, b"y\r\n")
    assert os.fstat(fd).st_size == 5
    os.close(fd)
    assert (tmp_path / "app").read_bytes() == b"x\ny\r\n"
    os.close(root)


@windows_only
def test_open_regular_refuses_a_link_and_opens_a_plain_file(tmp_path, winfs):
    (tmp_path / "f.txt").write_text("hello")
    symlink(tmp_path / "ln.txt", tmp_path / "f.txt")
    fd = fsops.open_regular(tmp_path / "f.txt")
    assert os.read(fd, 10) == b"hello"
    os.close(fd)
    with pytest.raises(OSError):
        fsops.open_regular(tmp_path / "ln.txt")


# ---- create once -----------------------------------------------------------------------------------------------

@windows_only
def test_create_once_creates_the_file_once_and_a_second_call_does_not_overwrite_it(tmp_path, winfs):
    root = fsops.open_dir(tmp_path)
    assert fsops.create_once(root, "base.json", b"one") is True
    assert fsops.create_once(root, "base.json", b"two") is False
    assert (tmp_path / "base.json").read_bytes() == b"one"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["base.json"]  # no temporary file left
    os.close(root)


@windows_only
def test_create_once_does_not_write_through_a_link_planted_at_the_name(tmp_path, winfs):
    (tmp_path / "target.txt").write_text("keep")
    symlink(tmp_path / "base.json", tmp_path / "target.txt")
    root = fsops.open_dir(tmp_path)
    assert fsops.create_once(root, "base.json", b"new") is False
    assert (tmp_path / "target.txt").read_text() == "keep"
    os.close(root)


@windows_only
def test_create_new_refuses_a_name_that_exists(tmp_path, winfs):
    (tmp_path / "f").write_text("x")
    root = fsops.open_dir(tmp_path)
    with pytest.raises(FileExistsError):
        fsops.create_new("f", 0o600, root)
    os.close(fsops.create_new("g", 0o600, root))
    os.close(root)


@windows_only
def test_unlink_at_removes_a_junction_without_following_it_and_never_a_real_folder(tmp_path, winfs):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "keep.txt").write_text("k")
    junction(tmp_path / "jn", tmp_path / "real")
    root = fsops.open_dir(tmp_path)
    fsops.unlink_at("jn", root)
    assert not (tmp_path / "jn").exists() and (tmp_path / "real" / "keep.txt").exists()
    with pytest.raises(OSError):
        fsops.unlink_at("real", root)
    assert (tmp_path / "real").is_dir()
    os.close(root)


# ---- the owner check -------------------------------------------------------------------------------------------

@windows_only
def test_a_folder_the_user_made_is_theirs(tmp_path, winfs):
    root = fsops.open_dir(tmp_path)
    assert fsops.owned_by_me(root) is True
    assert fsops.owned_by_me(tmp_path) is True  # by path, opened without following a link
    os.close(root)


@windows_only
def test_a_folder_owned_by_another_sid_is_refused_with_a_stub_token(tmp_path, winfs, monkeypatch):
    """Giving a folder to another owner needs a privilege, so the token is stubbed: the folder is the user's own and
    the process claims only the SID S-1-5-18 (SYSTEM) and so is not its owner."""
    system = bytes([1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0])
    monkeypatch.setattr(winfs, "_token_sids", lambda: frozenset({system}))
    root = fsops.open_dir(tmp_path)
    assert fsops.owned_by_me(root) is False
    assert fsops.owned_by_me(tmp_path) is False
    with pytest.raises(UsageError, match="not owned by you"):
        _vet_root(root, tmp_path)
    os.close(root)


@windows_only
def test_a_bad_argument_to_the_owner_check_is_a_refusal_not_a_crash(tmp_path, winfs, monkeypatch):
    import ctypes

    root = fsops.open_dir(tmp_path)

    def bad(fd):
        raise ctypes.ArgumentError("argument 1: wrong type")

    monkeypatch.setattr(winfs, "owner_sid", bad)
    assert fsops.owned_by_me(root) is False
    monkeypatch.undo()
    assert fsops.owned_by_me(2**80) is False
    assert fsops.owned_by_me(-5) is False
    os.close(root)


@windows_only
def test_when_the_owner_cannot_be_read_the_folder_is_refused_not_passed(tmp_path, winfs, monkeypatch):
    def broken():
        raise OSError("no token")

    monkeypatch.setattr(winfs, "_token_sids", broken)
    root = fsops.open_dir(tmp_path)
    assert fsops.owned_by_me(root) is False
    with pytest.raises(UsageError, match="owner could not be read"):
        _vet_root(root, tmp_path)
    monkeypatch.undo()

    def no_owner(fd):
        raise OSError("no descriptor")

    monkeypatch.setattr(winfs, "owner_sid", no_owner)
    assert fsops.owned_by_me(root) is False
    os.close(root)


@windows_only
def test_a_state_root_that_is_a_junction_is_refused(tmp_path, winfs):
    (tmp_path / "real").mkdir()
    junction(tmp_path / "state", tmp_path / "real")
    with pytest.raises(UsageError):
        _open_state_root(tmp_path / "state", tmp_path / "repo")


@windows_only
def test_a_state_root_named_by_its_8_3_short_name_is_accepted_not_refused_as_changed(tmp_path, winfs):
    import ctypes

    long = tmp_path / "a-long-state-folder-name"
    long.mkdir()
    buf = ctypes.create_unicode_buffer(520)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(long), buf, 520) or buf.value.lower() == str(long).lower():
        pytest.skip("this volume has no 8.3 short names (they are turned off)")
    root = _open_state_root(Path(buf.value), tmp_path / "repo")
    assert os.path.normcase(winfs.final_path(root)) == os.path.normcase(str(long))
    os.close(root)


@windows_only
def test_the_open_state_root_cannot_be_swapped_for_a_link_after_the_check(tmp_path, winfs):
    (tmp_path / "elsewhere").mkdir()
    root = tmp_path / "state"
    fd = _open_state_root(root, tmp_path / "repo")
    try:
        with pytest.raises(OSError):  # NTFS refuses to rename a folder that is held open
            os.rename(root, tmp_path / "moved")
        folder = _open_state(fd, root, ("session-verdict", SID))
        os.close(folder)
    finally:
        os.close(fd)
    assert list((tmp_path / "elsewhere").iterdir()) == []
    assert (root / "session-verdict" / SID).is_dir()


@windows_only
def test_the_state_folder_opens_below_the_root_and_a_session_folder_that_is_a_junction_is_refused(tmp_path, winfs):
    (tmp_path / "other").mkdir()
    root = _open_state_root(tmp_path / "state", tmp_path / "repo")
    fd = _open_state(root, tmp_path / "state", ("session-verdict", SID))
    os.close(fd)
    winfs.release()
    os.rmdir(tmp_path / "state" / "session-verdict" / SID)
    junction(tmp_path / "state" / "session-verdict" / SID, tmp_path / "other")
    with pytest.raises(UsageError):
        _open_state(root, tmp_path / "state", ("session-verdict", SID))
    os.close(root)


# ---- the state folder path -------------------------------------------------------------------------------------

@windows_only
def test_the_state_folder_is_under_localappdata(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    assert _out_dir(None, SID) == tmp_path / "lad" / "session-verdict" / SID
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert _out_dir(None, SID) == tmp_path / "xdg" / "session-verdict" / SID


@windows_only
def test_without_localappdata_the_state_folder_is_under_the_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    assert _out_dir(None, SID) == tmp_path / "profile" / "AppData" / "Local" / "session-verdict" / SID
    monkeypatch.setenv("LOCALAPPDATA", "relative\\local")  # a relative one is ignored, as XDG_STATE_HOME is
    assert _out_dir(None, SID) == tmp_path / "profile" / "AppData" / "Local" / "session-verdict" / SID


# ---- record-base, end to end -----------------------------------------------------------------------------------

@windows_only
def test_record_base_creates_base_json_once_and_a_second_firing_does_not_overwrite_it(tmp_path, monkeypatch, capsys,
                                                                                      winfs):
    import io

    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when="2026-12-01T09:00:00Z")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)

    def fire(source):
        data = (HOOK % (source, json.dumps(str(repo)))).encode("utf-8")
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
        code = main(["record-base"])
        out = capsys.readouterr()
        assert (code, out.out, out.err) == (0, "", "")

    folder = tmp_path / "state" / "session-verdict" / SID
    fire("startup")
    first = (folder / "base.json").read_bytes()
    assert json.loads(first)["source"] == "startup"
    fire("resume")
    assert (folder / "base.json").read_bytes() == first
    events = (folder / "base-events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(events) == 1 and json.loads(events[0])["source"] == "resume"
    assert not any(p.name.endswith(".tmp") for p in folder.iterdir())
