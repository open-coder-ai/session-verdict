"""Tests for the re-run: the copy of the working tree, the process handling and how a result is read."""

import contextlib
import errno
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, run, write

from session_verdict import gitrepo, rerun
from session_verdict.gitrepo import GitError, UnsafeRepoConfig
from session_verdict.rerun import RawRun, classify, prepare_copy, rerun_all, run_step
from session_verdict.setting import Setting, Step

WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
# on Windows the run also holds the LOCALAPPDATA and APPDATA folders the re-run creates (SV-WIN-GO)
RUN_FOLDERS = ["home", "local", "roaming", "tmp"] if sys.platform == "win32" else ["home", "tmp"]


def posix_only(reason: str):
    """Skip on Windows a test that pins a POSIX-only behaviour; tests/test_rerun_nt.py has the Windows side."""
    return pytest.mark.skipif(os.name == "nt", reason=reason)


# Variables the OS itself puts into every process's environment, whatever the parent passed.
OS_INJECTED = {"__CF_USER_TEXT_ENCODING"}  # macOS


def dirs(tmp_path):
    """A work folder and a run folder."""
    wd, rr = tmp_path / "wd", tmp_path / "run"
    wd.mkdir()
    rr.mkdir()
    return wd, rr


def base_repo(tmp_path):
    """A repo with a committed link out of the repo, a changed file, an untracked file and an ignored one."""
    repo = tmp_path / "repo"
    make_repo(repo, {"changed.py": "old\n", ".gitignore": "ignored.txt\n"}, when=WHEN)
    os.symlink("../outside", repo / "link")
    commit_all(repo, "link", WHEN)
    write(repo, {"changed.py": "new\n", "new.py": "print(1)\n", "ignored.txt": "secret\n"})
    return repo


def snapshot(root: Path):
    """Every path under root, .git included, with its lstat mode, size and mtime."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            st = os.lstat(os.path.join(dirpath, name))
            out[os.path.relpath(os.path.join(dirpath, name), root)] = (st.st_mode, st.st_size, st.st_mtime_ns)
    return out


def _alive_nt(pid: int) -> bool:
    """Whether a Windows process is still running after a short grace (os.kill(pid, 0) would end it there)."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    for _ in range(100):
        handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            if k32.WaitForSingleObject(handle, 0) != 0x102:  # not WAIT_TIMEOUT: it has ended
                return False
        finally:
            k32.CloseHandle(handle)
        time.sleep(0.05)
    return True


def child_pid_alive(pid_text: str) -> bool:
    """Whether a process is still running (a zombie counts as dead), after a short grace for SIGKILL to land."""
    pid = int(pid_text)
    if os.name == "nt":
        return _alive_nt(pid)
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        if os.path.exists("/proc"):
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except FileNotFoundError:
                return False
        else:
            state = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                timeout=10, check=False,
            ).stdout.strip()[:1]
        if state in ("Z", ""):
            return False
        time.sleep(0.05)
    return True


def test_no_shell_is_involved(tmp_path):
    wd, rr = dirs(tmp_path)
    raw = run_step(Step("t", (PY, "-c", "import sys; print(sys.argv[1])", "a; touch x $(id)"), 30), wd, rr)
    assert raw.output.strip() == "a; touch x $(id)" and not (wd / "x").exists()
    assert raw.exit_code == 0 and raw.signal is None and not raw.timed_out


@posix_only("the Windows copy does not recreate links; it lists them (design 3.1), tested in test_rerun_nt")
def test_copy_includes_uncommitted_and_untracked_and_keeps_links(tmp_path):
    repo = base_repo(tmp_path)
    dest = tmp_path / "copy"
    info = prepare_copy(repo, dest)
    assert (dest / "new.py").exists() and (dest / "link").is_symlink() and os.readlink(dest / "link") == "../outside"
    assert info.outside_links == ("link",) and info.uncommitted == ("changed.py", "new.py")
    assert (dest / "changed.py").read_text() == "new\n" and not (dest / "ignored.txt").exists()
    assert info.head == run(repo, "rev-parse", "HEAD").strip()
    assert run(dest, "rev-parse", "HEAD").strip() == info.head
    assert run(dest, "status", "--porcelain").splitlines() == [" M changed.py", "?? new.py"]


def test_copy_is_detached_at_head(tmp_path):
    repo = base_repo(tmp_path)
    dest = tmp_path / "copy"
    prepare_copy(repo, dest)
    with pytest.raises(subprocess.CalledProcessError):
        run(dest, "symbolic-ref", "-q", "HEAD")


@posix_only("needs os.mkfifo, symlink recreation and permission bits, none of which exist on Windows")
def test_copy_deletions_links_modes_and_special_files(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"gone.py": "x\n", "fifo.txt": "x\n", "dir/keep.txt": "k\n", "run.sh": "#!/bin/sh\n"}, when=WHEN)
    (repo / "gone.py").unlink()
    (repo / "fifo.txt").unlink()
    os.mkfifo(repo / "fifo.txt")
    os.chmod(repo / "run.sh", 0o755)
    write(repo, {"dir/sub/new.txt": "n\n"})
    os.symlink("/etc/passwd", repo / "abs_link")
    os.symlink("dir/keep.txt", repo / "in_link")
    os.symlink("../../x", repo / "dir" / "up_link")
    run(repo, "init", "-q", "emb/inner")
    dest = tmp_path / "copy"
    info = prepare_copy(repo, dest)
    assert not os.path.lexists(dest / "gone.py")
    assert (dest / "fifo.txt").read_text() == "x\n"  # a FIFO is skipped: the committed file stays
    assert (dest / "dir" / "sub" / "new.txt").read_text() == "n\n"
    assert os.stat(dest / "run.sh").st_mode & 0o111
    assert os.readlink(dest / "abs_link") == "/etc/passwd" and os.readlink(dest / "in_link") == "dir/keep.txt"
    assert info.outside_links == ("abs_link", "dir/up_link")
    assert info.uncommitted == ("abs_link", "dir/sub/new.txt", "dir/up_link", "gone.py", "in_link", "run.sh")
    assert not (dest / "emb").exists()


def test_copy_writes_through_no_link_in_the_copy(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    escape = tmp_path / "escape"
    escape.mkdir()
    os.symlink(str(escape), repo / "d")
    commit_all(repo, "link dir", WHEN)
    (repo / "d").unlink()
    write(repo, {"d/f.txt": "f\n"})
    dest = tmp_path / "copy"
    info = prepare_copy(repo, dest)
    assert (dest / "d").is_dir() and not (dest / "d").is_symlink() and (dest / "d" / "f.txt").read_text() == "f\n"
    assert list(escape.iterdir()) == [] and info.uncommitted == ("d", "d/f.txt")


def test_overlay_replaces_a_link_in_the_copy_rather_than_writing_through_it(tmp_path):
    top, copy, escape = tmp_path / "top", tmp_path / "copy", tmp_path / "escape"
    write(top, {"d/f.txt": "f\n"})
    copy.mkdir()
    escape.mkdir()
    os.symlink(str(escape), copy / "d")
    assert rerun._overlay(top, copy, "?", "d/f.txt", 1 << 30) == (top / "d" / "f.txt").stat().st_size
    assert not (copy / "d").is_symlink() and (copy / "d" / "f.txt").read_text() == "f\n"
    assert list(escape.iterdir()) == []


@posix_only("on Windows a link in the source is skipped and listed, not an error; tested in test_rerun_nt")
def test_overlay_never_follows_a_link_in_the_source(tmp_path):
    top, copy, outside = tmp_path / "top", tmp_path / "copy", tmp_path / "outside"
    write(outside, {"f.txt": "secret\n"})
    top.mkdir()
    copy.mkdir()
    os.symlink(str(outside), top / "d")
    with pytest.raises(rerun.CopyError, match="cannot be opened"):
        rerun._overlay(top, copy, "M", "d/f.txt", 1 << 30)
    assert not os.path.lexists(copy / "d" / "f.txt")


def test_developer_tree_untouched(tmp_path):
    repo = base_repo(tmp_path)
    status = run(repo, "status", "--porcelain")
    before = snapshot(repo)
    where = tmp_path / "where.txt"
    script = "import os, sys; open(sys.argv[1], 'w').write(os.getcwd()); open('changed.py', 'w').write('run\\n')"
    setting = Setting((), (Step("touch", (PY, "-c", script, str(where)), 30),))
    results, info = rerun_all(repo, setting)
    assert results[0].outcome == "pass" and info is not None
    assert snapshot(repo) == before
    assert run(repo, "status", "--porcelain") == status
    copy = Path(where.read_text())
    assert copy != repo and not copy.exists() and not copy.parent.exists()


def test_hooks_never_run_in_copy(tmp_path, monkeypatch):
    marker = tmp_path / "marker"
    hooks = tmp_path / "global-hooks"
    hooks.mkdir()
    for name in ("post-checkout", "reference-transaction"):
        (hooks / name).write_text(f"#!/bin/sh\necho {name} >> '{marker}'\n")
        os.chmod(hooks / name, 0o755)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(f"[core]\n\thooksPath = {hooks.as_posix()}\n")  # a backslash is an escape here

    def plain_env():
        """A git that reads HOME/.gitconfig, whatever GIT_CONFIG_GLOBAL says, and has no fixed config."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        return env

    real_env = gitrepo._env

    def old_git_env(file_transport=False):
        """The real fixed config on top of a global config git still reads."""
        env = real_env(file_transport)
        env.pop("GIT_CONFIG_GLOBAL"), env.pop("GIT_CONFIG_NOSYSTEM")
        return {**plain_env(), **{k: v for k, v in env.items() if k.startswith("GIT_CONFIG_")}}

    monkeypatch.setattr(gitrepo, "_env", old_git_env)
    repo = tmp_path / "repo"
    head = make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    (repo / ".git" / "hooks" / "post-checkout").write_text(f"#!/bin/sh\necho repo >> '{marker}'\n")
    os.chmod(repo / ".git" / "hooks" / "post-checkout", 0o755)

    control = tmp_path / "control"  # the same env and commands, without the hooksPath overrides
    gitrepo._run(["git", "clone", "-q", "--no-checkout", "--", str(repo), str(control)], repo, plain_env())
    gitrepo._run(["git", "checkout", "-q", "--detach", head], control, plain_env())
    assert "post-checkout" in marker.read_text()
    marker.unlink()

    dest = tmp_path / "copy"
    prepare_copy(repo, dest)
    assert (dest / "a.txt").exists() and not marker.exists()
    config = (dest / ".git" / "config").read_text()
    empty = Path(config.split("hookspath = ")[1].splitlines()[0])
    assert empty.is_dir() and list(empty.iterdir()) == []


def test_unsafe_source_config_propagates_before_any_clone(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    with open(repo / ".git" / "config", "a") as f:
        f.write("[core]\n\tpager = touch marker\n")
    dest = tmp_path / "copy"
    with pytest.raises(UnsafeRepoConfig):
        prepare_copy(repo, dest)
    assert not dest.exists()
    with pytest.raises(UnsafeRepoConfig):
        rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))


def test_not_a_repo_could_not_run(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    with pytest.raises(GitError):
        prepare_copy(folder, tmp_path / "copy")
    results, info = rerun_all(folder, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert info is None and results[0].outcome == "could_not_run"
    assert results[0].reason.startswith("could not copy the working tree: not a git repository")


def test_unreadable_source_file_could_not_run(tmp_path, monkeypatch):
    repo = base_repo(tmp_path)

    def denied(*args):
        """Fail as an unreadable file would."""
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(rerun, "_open_regular", denied)
    results, info = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert info is None and results[0].outcome == "could_not_run" and results[0].code_checked == ""
    assert results[0].reason == "could not copy the working tree: [Errno 13] Permission denied"


def test_exit_127_could_not_run(tmp_path):
    assert classify(RawRun(127, None, False, ""), is_setup=False, setup_configured=True) == (
        "could_not_run", "exited 127 (command not found); never ran")
    wd, rr = dirs(tmp_path)
    raw = run_step(Step("t", ("session-verdict-no-such-command",), 30), wd, rr)
    assert raw.exit_code == 127


def test_exit_126_could_not_run(tmp_path):
    assert classify(RawRun(126, None, False, ""), is_setup=False, setup_configured=True) == (
        "could_not_run", "exited 126 (not executable); never ran")
    if os.name == "nt":  # no execute bit; tests/test_rerun_nt.py has the Windows case (not a valid program)
        return
    wd, rr = dirs(tmp_path)
    (wd / "tool").write_text("#!/bin/sh\n")
    os.chmod(wd / "tool", 0o644)
    raw = run_step(Step("t", (str(wd / "tool"),), 30), wd, rr)
    assert raw.exit_code == 126


def test_signal_named(tmp_path):
    assert classify(RawRun(None, 9, False, ""), is_setup=False, setup_configured=True) == ("failed", "killed by signal 9")
    if os.name == "nt":  # a Windows process has no signal exit; it ends with a code
        return
    wd, rr = dirs(tmp_path)
    raw = run_step(Step("t", (PY, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"), 30), wd, rr)
    assert (raw.exit_code, raw.signal, raw.timed_out) == (None, signal.SIGTERM, False)


def test_exit_n_failed_and_zero_passes():
    assert classify(RawRun(1, None, False, "1 failed in 0.1s"), is_setup=False, setup_configured=True) == (
        "failed", "exit 1")
    assert classify(RawRun(0, None, False, "3 passed in 0.1s"), is_setup=False, setup_configured=False) == (
        "pass", "")


def test_no_tests_collected():
    out = "no tests ran in 0.01s"
    assert classify(RawRun(5, None, False, out), is_setup=False, setup_configured=True) == (
        "could_not_run", "no tests collected")


def test_collection_error_depends_on_setup():
    out = "ImportError while importing test module"
    assert classify(RawRun(2, None, False, out), is_setup=False, setup_configured=True)[0] == "failed"
    assert classify(RawRun(2, None, False, out), is_setup=False, setup_configured=False) == (
        "could_not_run", 'no set-up command is listed; the code did not load')


def test_timeout_kills_the_process_group_and_stdin_is_closed(tmp_path):
    wd, rr = dirs(tmp_path)
    pid_file, got = tmp_path / "pid", tmp_path / "stdin"
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "open(sys.argv[1], 'w').write(str(child.pid))\n"
        "open(sys.argv[2], 'w').write(repr(sys.stdin.read()))\n"
        "time.sleep(60)\n"
    )
    raw = run_step(Step("t", (PY, "-c", script, str(pid_file), str(got)), 2), wd, rr)
    assert raw.timed_out and not child_pid_alive(pid_file.read_text())
    assert got.read_text() == "''"
    assert classify(raw, is_setup=False, setup_configured=True) == ("could_not_run", "timed out after 2 s")


def test_children_left_behind_are_killed(tmp_path):
    wd, rr = dirs(tmp_path)
    pid_file = tmp_path / "pid"
    script = (
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=subprocess.DEVNULL)\n"
        "open(sys.argv[1], 'w').write(str(child.pid))\n"
    )
    raw = run_step(Step("t", (PY, "-c", script, str(pid_file)), 30), wd, rr)
    assert raw.exit_code == 0 and not raw.timed_out and not child_pid_alive(pid_file.read_text())


def test_minimal_env(tmp_path, monkeypatch):
    # a user's own toolchain folders are passed through (tests below); this one has none
    for name in ("HOME", "USERPROFILE", "RUSTUP_HOME", "PYENV_ROOT", "ASDF_DATA_DIR", "VOLTA_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "nohome"))
    wd, rr = dirs(tmp_path)
    env = rerun._env(rr)
    # on Windows the list in data/rerun_env.json is added (names compared in upper case there)
    names = {"PATH", "LANG", "HOME", "TMPDIR"}
    if os.name == "nt":
        names |= {"SYSTEMROOT", "SYSTEMDRIVE", "PATHEXT", "COMSPEC", "USERPROFILE", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA"}
    assert {k.upper() for k in env} == names
    assert env["HOME"] == str(rr / "home") and env["TMPDIR"] == str(rr / "tmp")
    show = "import os; print(*[k + '=' + v for k, v in os.environ.items()], sep='\\n')"
    raw = run_step(Step("env", (PY, "-c", show) if os.name == "nt" else ("env",), 30), wd, rr)
    env_seen = dict(line.split("=", 1) for line in raw.output.splitlines())
    assert {k.upper() for k in env_seen} - OS_INJECTED == names
    assert env_seen["HOME"] == str(rr / "home") and Path(env_seen["HOME"]).is_dir()
    assert env_seen["TMPDIR"] == str(rr / "tmp") and Path(env_seen["TMPDIR"]).is_dir()


def test_output_keeps_head_and_tail(tmp_path):
    wd, rr = dirs(tmp_path)
    script = "import sys; sys.stdout.write('H' * 40000 + 'M' * 10000 + 'T' * 40000)"
    raw = run_step(Step("t", (PY, "-c", script), 30), wd, rr)
    assert raw.output.startswith("H" * 32000) and raw.output.endswith("T" * 32000)
    assert "M" not in raw.output and len(raw.output) < 64100


def test_rerun_all_setup_failure_and_code_checked(tmp_path):
    repo = base_repo(tmp_path)
    setting = Setting(
        (Step("install", (PY, "-c", "raise SystemExit(3)"), 30),),
        (Step("test", (PY, "-c", "pass"), 30),),
    )
    results, info = rerun_all(repo, setting)
    head = info.head[:7]
    checked = f"your files (commit {head} + 2 uncommitted files)"
    setup = results[0]
    assert (setup.name, setup.argv, setup.outcome, setup.reason, setup.exit_code) == (
        "setup", (PY, "-c", "raise SystemExit(3)"), "could_not_run", "install exit 3", 3)
    assert setup.code_checked == checked and (setup.passed, setup.failed) == (None, None)
    assert results[1].name == "test" and results[1].argv == (PY, "-c", "pass")
    assert (results[1].outcome, results[1].reason) == ("could_not_run", "setup failed: install exit 3")
    assert results[1].code_checked == checked


def test_rerun_all_runs_setup_then_commands_with_counts(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    setting = Setting(
        (Step("prep", (PY, "-c", "open('made.txt', 'w').write('m')"), 30),),
        (
            Step("test", (PY, "-c", "import os; assert os.path.exists('made.txt'); print('3 passed in 0.1s')"), 30),
            Step("lint", (PY, "-c", "print('1 failed, 2 passed in 0.1s'); raise SystemExit(1)"), 30),
        ),
    )
    results, info = rerun_all(repo, setting)
    assert [(r.name, r.outcome, r.reason, r.exit_code, r.passed, r.failed) for r in results] == [
        ("setup", "pass", "", 0, None, None),
        ("test", "pass", "", 0, 3, 0),
        ("lint", "failed", "exit 1", 1, 2, 1),
    ]
    assert results[0].code_checked == results[1].code_checked == f"head {info.head[:7]}" and info.uncommitted == ()
    assert results[0].argv == ()


def test_raw_run_file_is_not_left_in_the_run_folder(tmp_path):
    wd, rr = dirs(tmp_path)
    run_step(Step("t", (PY, "-c", "print(1)"), 30), wd, rr)
    assert sorted(p.name for p in rr.iterdir()) == RUN_FOLDERS
    assert stat.S_ISDIR(os.lstat(rr / "home").st_mode)


def test_setsid_descendant_is_swept(tmp_path):
    if not os.path.isdir("/proc"):
        pytest.skip("the sweep needs /proc; without it there is none (a known limit)")
    wd, rr = dirs(tmp_path)
    pid_file = tmp_path / "pid"
    script = (
        "import os, sys, time\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    os.setsid()\n"
        "    time.sleep(60)\n"
        "    os._exit(0)\n"
        "open(sys.argv[1], 'w').write(str(pid))\n"
    )
    raw = run_step(Step("t", (PY, "-c", script, str(pid_file)), 30), wd, rr)
    assert raw.exit_code == 0 and not child_pid_alive(pid_file.read_text())


@posix_only("on Windows every link in the working tree is listed, not only those that climb out; tested in test_rerun_nt")
def test_chained_in_repo_links_that_climb_out_are_outside(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"dir1/a.txt": "a\n"}, when=WHEN)
    os.symlink("..", repo / "dir1" / "q")
    os.symlink("q/..", repo / "dir1" / "p")
    info = prepare_copy(repo, tmp_path / "copy")
    assert info.outside_links == ("dir1/p",)


@contextlib.contextmanager
def _non_utf8_name_allowed():
    """Skip the test when the filesystem refuses a file name that is not UTF-8 (APFS: EILSEQ)."""
    try:
        yield
    except OSError as err:
        if err.errno != errno.EILSEQ:
            raise
        pytest.skip(f"this filesystem refuses a file name that is not UTF-8 (errno {errno.EILSEQ}, EILSEQ)")


@posix_only("Windows file names are not bytes: a name that is not UTF-8 cannot exist")
def test_non_utf8_name_round_trips(tmp_path):
    repo = tmp_path / "repo"
    name = os.fsdecode(b"bad\xff.txt")
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    with _non_utf8_name_allowed():
        (repo / name).write_text("old\n")
    commit_all(repo, "odd name", WHEN)
    (repo / name).write_text("new\n")
    dest = tmp_path / "copy"
    info = prepare_copy(repo, dest)
    assert info.uncommitted == (name,) and (dest / name).read_text() == "new\n"


def test_changed_entry_that_cannot_be_opened_fails_the_copy(tmp_path, monkeypatch):
    repo = base_repo(tmp_path)
    monkeypatch.setattr(rerun, "uncommitted", lambda top: [("M", "missing.txt")])
    with pytest.raises(rerun.CopyError):
        prepare_copy(repo, tmp_path / "copy")
    results, info = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert info is None and results[0].outcome == "could_not_run"
    assert results[0].reason == "could not copy the working tree: missing.txt is listed as changed but cannot be opened"


def test_overlay_is_capped(tmp_path, monkeypatch):
    repo = base_repo(tmp_path)
    total = sum((repo / name).stat().st_size for name in ("changed.py", "new.py"))  # 13 where \n is one byte
    monkeypatch.setattr(rerun, "_OVERLAY_CAP", total - 1)
    with pytest.raises(rerun.CopyError):
        prepare_copy(repo, tmp_path / "copy")
    results, info = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert info is None and results[0].reason == 'could not copy the working tree: files not yet committed add up to more than 1 GiB'
    monkeypatch.setattr(rerun, "_OVERLAY_CAP", total)
    assert prepare_copy(repo, tmp_path / "copy2").uncommitted == ("changed.py", "new.py")


def test_sparse_file_counts_by_size(tmp_path, monkeypatch):
    repo = base_repo(tmp_path)
    with open(repo / "huge.bin", "wb") as f:
        f.truncate(2 << 30)
    results, info = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert info is None and results[0].reason == 'could not copy the working tree: files not yet committed add up to more than 1 GiB'


@posix_only("Windows refuses to delete the folder a running step sits in")
def test_a_step_deleting_the_run_folder_does_not_crash_the_run(tmp_path):
    repo = base_repo(tmp_path)
    wipe = "import os, shutil; shutil.rmtree(os.path.dirname(os.environ['HOME']))"
    results, info = rerun_all(repo, Setting((Step("wipe", (PY, "-c", wipe), 30),), (Step("t", (PY, "-c", "pass"), 30),)))
    assert [r.name for r in results] == ["setup", "t"] and results[0].outcome == "pass"
    assert info is not None and (results[1].outcome, results[1].reason) == (
        "could_not_run", 'could not start: the copy of your files is gone')


@posix_only("Windows refuses to delete the folder a running step sits in")
def test_a_step_deleting_the_tree_is_not_command_not_found(tmp_path):
    repo = base_repo(tmp_path)
    wipe = "import os, shutil; shutil.rmtree(os.getcwd())"
    setting = Setting((), (Step("wipe", (PY, "-c", wipe), 30), Step("t", (PY, "-c", "pass"), 30)))
    results, _ = rerun_all(repo, setting)
    assert results[0].outcome == "pass"
    assert (results[1].outcome, results[1].reason) == (
        "could_not_run", 'could not start: the copy of your files is gone')


def test_missing_cwd_is_not_mapped_to_127(tmp_path):
    wd, rr = dirs(tmp_path)
    raw = run_step(Step("t", (PY, "-c", "pass"), 30), wd / "gone", rr)
    assert classify(raw, is_setup=False, setup_configured=True) == (
        "could_not_run", 'could not start: the copy of your files is gone')


def test_a_read_only_run_folder_does_not_crash_the_run(tmp_path):
    repo = base_repo(tmp_path)
    lock = "import os; os.chmod(os.path.dirname(os.environ['HOME']), 0o500)"
    where = tmp_path / "where.txt"
    note = "import os, sys; open(sys.argv[1], 'w').write(os.path.dirname(os.environ['HOME']))"
    setting = Setting((Step("lock", (PY, "-c", lock), 30),), (Step("t", (PY, "-c", note, str(where)), 30),))
    results, _ = rerun_all(repo, setting)
    assert [(r.name, r.outcome) for r in results] == [("setup", "pass"), ("t", "pass")]
    assert not Path(where.read_text()).exists()


def test_output_file_is_not_in_the_run_folder(tmp_path):
    wd, rr = dirs(tmp_path)
    look = "import os; print(sorted(os.listdir(os.path.dirname(os.environ['HOME']))))"
    raw = run_step(Step("t", (PY, "-c", look), 30), wd, rr)
    assert raw.output.strip() == str(RUN_FOLDERS)


def test_no_setup_configured_gives_no_setup_row(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    results, _ = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert [r.name for r in results] == ["t"]


@posix_only("the step ends itself with SIGKILL; a Windows process has exit codes, not signals")
def test_setup_row_stops_at_the_first_failing_step(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    marker = tmp_path / "third-ran"
    setting = Setting(
        (Step("setup 1", (PY, "-c", "pass"), 30), Step("setup 2", (PY, "-c", "import os; os.kill(os.getpid(), 9)"), 30),
         Step("setup 3", (PY, "-c", f"open({str(marker)!r}, 'w')"), 30)),
        (Step("test", (PY, "-c", "pass"), 30),),
    )
    results, _ = rerun_all(repo, setting)
    setup = results[0]
    assert (setup.name, setup.outcome, setup.reason, setup.exit_code, setup.signal) == (
        "setup", "could_not_run", "setup 2 killed by signal 9", None, 9)
    assert setup.argv == setting.setup[1].argv and not marker.exists()
    assert results[1].reason == "setup failed: setup 2 killed by signal 9"


def test_setup_row_when_the_copy_cannot_be_made(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    setting = Setting((Step("setup 1", (PY, "-c", "pass"), 30),), (Step("t", (PY, "-c", "pass"), 30),))
    results, info = rerun_all(folder, setting)
    assert info is None and [(r.name, r.outcome, r.code_checked) for r in results] == [
        ("setup", "could_not_run", ""), ("t", "could_not_run", "")]
    assert results[0].reason == results[1].reason
    assert results[0].reason.startswith("could not copy the working tree: not a git repository")


def test_a_copy_error_names_no_temporary_path(tmp_path, monkeypatch):
    repo = base_repo(tmp_path)

    def missing(*args):
        """Fail as a file gone mid-copy would, naming the file in the temporary folder."""
        raise FileNotFoundError(2, "No such file or directory", "/var/folders/session-verdict-x1y2/tree/a.py")

    monkeypatch.setattr(rerun, "_open_regular", missing)
    results, _ = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert results[0].reason == "could not copy the working tree: [Errno 2] No such file or directory"

    def clone_failed(repo, dest):
        """Fail as git does, naming the folder it was cloning into."""
        raise rerun.GitError(f"git clone failed (exit 128): fatal: could not create work tree dir '{dest}'")

    monkeypatch.setattr(rerun, "prepare_copy", clone_failed)
    results, _ = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert results[0].reason == ("could not copy the working tree: git clone failed (exit 128): fatal: could not "
                                 "create work tree dir '<copy>/tree'")
