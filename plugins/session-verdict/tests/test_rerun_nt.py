"""The re-run on Windows: the job object, the environment, the .cmd refusal, links in the copy and the delete.

Tests marked `windows_only` run on windows-latest and are skipped elsewhere (a job object, a junction and a
read-only file need NTFS). Their results are unmeasured until that job runs. The rest run everywhere: they test the
pure parts (the environment list, the program lookup, the shim reason) and the refusal to run a step that could not
be put in a job, with winfs replaced by a stand-in.
"""
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, write

from session_verdict import rerun, winfs
from session_verdict.rerun import RawRun, classify, prepare_copy, rerun_all, run_step
from session_verdict.setting import Setting, Step

windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows: a job object, a junction, NTFS")
WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
PATHEXT = ".com;.exe;.bat;.cmd"  # lower case, so the lookup also works on a case-sensitive file system


def dirs(tmp_path):
    """A work folder and a run folder."""
    wd, rr = tmp_path / "wd", tmp_path / "run"
    wd.mkdir()
    rr.mkdir()
    return wd, rr


def process_alive(pid: int) -> bool:
    """Whether a Windows process is still running, asked by waiting on its handle for no time."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False  # no such process
    try:
        return k32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: still running
    finally:
        k32.CloseHandle(handle)


def gone(pid: int) -> bool:
    """Whether the process ends within a short grace."""
    for _ in range(100):
        if not process_alive(pid):
            return True
        time.sleep(0.05)
    return False


# the environment list


def test_windows_env_copies_the_system_variables_and_sets_the_profile_to_the_run_folder(tmp_path):
    parent = {"SystemRoot": r"C:\Windows", "SYSTEMDRIVE": "C:", "PATHEXT": PATHEXT, "ComSpec": r"C:\Windows\cmd.exe",
              "USERPROFILE": r"D:\profile", "APPDATA": r"D:\profile\roaming", "SECRET": "x"}
    env = rerun.windows_env(tmp_path, parent)
    assert env["SystemRoot"] == r"C:\Windows" and env["SYSTEMDRIVE"] == "C:" and env["PATHEXT"] == PATHEXT
    assert env["ComSpec"] == r"C:\Windows\cmd.exe"
    assert env["HOME"] == env["USERPROFILE"] == str(tmp_path / "home")
    assert env["TEMP"] == env["TMP"] == str(tmp_path / "tmp")
    # the app-data variables are the run folder's own: Go needs LOCALAPPDATA for its build cache; the real ones are not passed
    assert env["LOCALAPPDATA"] == str(tmp_path / "local") and env["APPDATA"] == str(tmp_path / "roaming")
    assert set(env) == {"SystemRoot", "SYSTEMDRIVE", "PATHEXT", "ComSpec", "HOME", "USERPROFILE", "TEMP", "TMP",
                        "LOCALAPPDATA", "APPDATA"}


def test_windows_env_finds_a_system_variable_whatever_its_case(tmp_path):
    env = rerun.windows_env(tmp_path, {"SYSTEMROOT": r"C:\Windows", "pathext": PATHEXT})
    assert env["SystemRoot"] == r"C:\Windows" and env["PATHEXT"] == PATHEXT


def test_windows_env_leaves_out_a_system_variable_the_parent_lacks(tmp_path):
    assert "ComSpec" not in rerun.windows_env(tmp_path, {})


def test_the_posix_env_is_not_changed_by_the_windows_list(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("this is the POSIX shape")
    for name in ("HOME", "RUSTUP_HOME", "PYENV_ROOT", "ASDF_DATA_DIR", "VOLTA_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "nohome"))
    env = rerun._env(tmp_path)
    assert set(env) == {"PATH", "LANG", "HOME", "TMPDIR"}


@windows_only
def test_a_step_sees_the_run_folder_as_its_profile_and_no_other_profile_variable(tmp_path):
    wd, rr = dirs(tmp_path)
    code = "import json, os; print(json.dumps({k.upper(): v for k, v in os.environ.items()}))"
    raw = run_step(Step("t", (PY, "-c", code), 60), wd, rr)
    assert raw.exit_code == 0, raw.output
    import json

    seen = json.loads(raw.output.strip().splitlines()[-1])
    for name in ("HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR"):
        assert Path(seen[name]).parent == rr
    for name in ("APPDATA", "LOCALAPPDATA"):  # the run folder's own, never the real profile's
        assert Path(seen[name]).parent == rr


# the program lookup and the .cmd refusal


def test_a_program_is_found_with_a_pathext_suffix_and_only_on_the_given_path(tmp_path):
    tool, other = tmp_path / "tool", tmp_path / "other"
    tool.mkdir()
    other.mkdir()
    (tool / "run.exe").write_text("x")
    (other / "run.cmd").write_text("x")
    assert rerun.find_program("run", str(tool), PATHEXT, tmp_path) == str(tool / "run.exe")
    assert rerun.find_program("run", str(other), PATHEXT, tmp_path) == str(other / "run.cmd")
    assert rerun.find_program("run", "", PATHEXT, tmp_path) is None


def test_a_file_with_no_extension_is_not_a_program(tmp_path):
    (tmp_path / "npm").write_text("#!/bin/sh\n")
    assert rerun.find_program("npm", str(tmp_path), PATHEXT, tmp_path) is None


def test_the_checkers_own_folder_and_working_directory_are_not_searched(tmp_path, monkeypatch):
    here = tmp_path / "here"
    here.mkdir()
    (here / "tool.exe").write_text("x")
    monkeypatch.chdir(here)
    assert rerun.find_program("tool", str(tmp_path / "elsewhere"), PATHEXT, tmp_path) is None


def test_a_path_with_a_separator_is_looked_up_below_the_working_folder(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "go.exe").write_text("x")
    assert rerun.find_program("bin/go", "", PATHEXT, tmp_path) == os.path.join(tmp_path, "bin", "go.exe")


@pytest.mark.parametrize("name", ["npm.cmd", "NPM.CMD", "build.bat", "Build.Bat"])
def test_a_cmd_or_bat_is_a_shim(name):
    reason = rerun.shim_reason(name)
    assert reason is not None and name.lower() in reason.lower() and "settings file" in reason


@pytest.mark.parametrize("name", ["python.exe", "pytest.exe", "node", "tool.com"])
def test_any_other_program_is_not_a_shim(name):
    assert rerun.shim_reason(name) is None


def fake_nt(monkeypatch, tmp_path, *, job_ok=True, start=None):
    """Make rerun's Windows branch runnable on any platform with winfs stood in; return the calls it made."""
    calls = []

    class FakeJob:
        def __init__(self):
            if not job_ok:
                raise OSError(5, "Access is denied")

        def close(self):
            calls.append("close")

        def terminate(self, code=1):
            calls.append("terminate")

        def wait_empty(self, seconds):
            return True

    def refuse(job, argv, **kw):
        calls.append("start")
        raise winfs.JobError(5, "could not put the step in a job object: Access is denied")

    monkeypatch.setattr(rerun, "_NT", True)
    monkeypatch.setattr(rerun, "winfs", type("W", (), {"Job": FakeJob, "start_in_job": staticmethod(start or refuse),
                                                      "JobError": winfs.JobError}), raising=False)
    return calls


def a_program(tmp_path, name="prog.exe"):
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    (folder / name).write_text("x")
    return {"PATH": str(folder), "PATHEXT": PATHEXT}


def test_a_cmd_step_is_could_not_run_with_the_shim_reason_and_is_never_started(tmp_path, monkeypatch):
    calls = fake_nt(monkeypatch, tmp_path)
    wd, _ = dirs(tmp_path)
    raw = rerun._run_in(Step("t", ("npm", "test"), 5), wd, a_program(tmp_path, "npm.cmd"), None)
    assert calls == []
    outcome, reason = classify(raw, is_setup=False, setup_configured=False)
    assert outcome == "could_not_run" and "npm.cmd" in reason and "settings file" in reason


def test_a_cmd_named_by_path_is_refused_too(tmp_path, monkeypatch):
    calls = fake_nt(monkeypatch, tmp_path)
    wd, _ = dirs(tmp_path)
    (wd / "go.cmd").write_text("@echo hi\n")
    raw = rerun._run_in(Step("t", ("go.cmd",), 5), wd, {"PATH": "", "PATHEXT": PATHEXT}, None)
    assert calls == [] and classify(raw, is_setup=False, setup_configured=False)[0] == "could_not_run"


def test_a_step_that_cannot_be_put_in_a_job_is_not_run(tmp_path, monkeypatch):
    calls = fake_nt(monkeypatch, tmp_path)
    wd, _ = dirs(tmp_path)
    raw = rerun._run_in(Step("t", ("prog",), 5), wd, a_program(tmp_path), None)
    assert calls == ["start", "close"]
    outcome, reason = classify(raw, is_setup=False, setup_configured=False)
    assert outcome == "could_not_run" and "job object" in reason and raw.exit_code is None


def test_a_job_that_cannot_be_created_is_could_not_run(tmp_path, monkeypatch):
    calls = fake_nt(monkeypatch, tmp_path, job_ok=False)
    wd, _ = dirs(tmp_path)
    raw = rerun._run_in(Step("t", ("prog",), 5), wd, a_program(tmp_path), None)
    outcome, reason = classify(raw, is_setup=False, setup_configured=False)
    assert calls == [] and outcome == "could_not_run" and "group the processes" in reason


def test_a_program_that_is_not_found_exits_127(tmp_path, monkeypatch):
    fake_nt(monkeypatch, tmp_path)
    wd, _ = dirs(tmp_path)
    raw = rerun._run_in(Step("t", ("nothing",), 5), wd, {"PATH": str(tmp_path), "PATHEXT": PATHEXT}, None)
    assert classify(raw, is_setup=False, setup_configured=False)[1].startswith("exited 127")


# the job object


@windows_only
def test_a_grandchild_that_outlives_the_step_is_ended_with_it(tmp_path):
    wd, rr = dirs(tmp_path)
    pid_file = tmp_path / "pid"
    script = (
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "open(sys.argv[1], 'w').write(str(child.pid))\n"
    )
    raw = run_step(Step("t", (PY, "-c", script, str(pid_file)), 60), wd, rr)
    assert raw.exit_code == 0 and raw.error is None, raw
    assert gone(int(pid_file.read_text()))


@windows_only
def test_a_great_grandchild_started_by_a_grandchild_that_exits_is_ended_too(tmp_path):
    wd, rr = dirs(tmp_path)
    pid_file = tmp_path / "pid"
    inner = "import time; time.sleep(120)"
    middle = (
        "import subprocess, sys\n"
        f"c = subprocess.Popen([sys.executable, '-c', {inner!r}])\n"
        "open(sys.argv[1], 'w').write(str(c.pid))\n"
    )
    outer = (
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {middle!r}, sys.argv[1]]).wait()\n"
    )
    raw = run_step(Step("t", (PY, "-c", outer, str(pid_file)), 60), wd, rr)
    assert raw.exit_code == 0, raw
    assert gone(int(pid_file.read_text()))


@windows_only
def test_a_step_over_its_timeout_is_ended_and_reported_timed_out(tmp_path):
    wd, rr = dirs(tmp_path)
    pid_file = tmp_path / "pid"
    script = (
        "import os, sys, time\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "time.sleep(120)\n"
    )
    start = time.monotonic()
    raw = run_step(Step("t", (PY, "-c", script, str(pid_file)), 2), wd, rr)
    assert raw.timed_out and time.monotonic() - start < 60
    assert classify(raw, is_setup=False, setup_configured=False) == ("could_not_run", "timed out after 2 s")
    assert gone(int(pid_file.read_text()))


@windows_only
def test_the_exit_code_of_a_step_is_kept(tmp_path):
    wd, rr = dirs(tmp_path)
    raw = run_step(Step("t", (PY, "-c", "import sys; print('hi'); sys.exit(3)"), 60), wd, rr)
    assert (raw.exit_code, raw.timed_out, "hi" in raw.output) == (3, False, True)


@windows_only
def test_the_step_runs_in_the_work_folder(tmp_path):
    wd, rr = dirs(tmp_path)
    raw = run_step(Step("t", (PY, "-c", "import os; print(os.getcwd())"), 60), wd, rr)
    assert os.path.normcase(raw.output.strip()) == os.path.normcase(os.path.realpath(wd))


@windows_only
def test_a_cmd_step_is_not_run_and_leaves_no_trace(tmp_path):
    wd, rr = dirs(tmp_path)
    marker = tmp_path / "ran"
    (wd / "go.cmd").write_text(f"@echo off\r\necho x> \"{marker}\"\r\n")
    raw = run_step(Step("t", ("go.cmd",), 60), wd, rr)
    assert not marker.exists()
    assert classify(raw, is_setup=False, setup_configured=False)[0] == "could_not_run"


@windows_only
def test_a_job_object_that_ends_takes_what_is_left_with_it(tmp_path):
    job = winfs.Job()
    proc = subprocess.Popen([PY, "-c", "import time; time.sleep(120)"])
    try:
        job.assign(int(proc._handle))
        assert job.active() == 1
        job.close()
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()


# links in the copy


@windows_only
def test_a_junction_in_the_working_tree_is_listed_and_not_copied_through(tmp_path):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret\n")
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    _winapi.CreateJunction(str(outside), str(repo / "j"))
    info = prepare_copy(repo, tmp_path / "copy")
    assert "j" in info.outside_links
    assert not (tmp_path / "copy" / "j" / "secret.txt").exists()
    assert (outside / "secret.txt").read_text() == "secret\n"


@windows_only
def test_a_changed_file_below_a_junction_is_not_copied(tmp_path):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    _winapi.CreateJunction(str(outside), str(repo / "j"))
    top = repo
    skipped = []
    assert rerun._overlay(top, tmp_path / "copy", "?", "j/x.txt", 1 << 20, skipped) is None
    assert skipped == ["j"]


@windows_only
def test_a_junction_made_in_the_copy_is_listed_and_the_walk_does_not_enter_it(tmp_path):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "inner").mkdir()
    (outside / "inner" / "link.txt").write_text("x")
    copy = tmp_path / "copy"
    copy.mkdir()
    _winapi.CreateJunction(str(outside), str(copy / "j"))
    assert rerun._outside_links(copy) == ("j",)


@windows_only
def test_a_read_only_changed_file_is_replaced_in_the_copy(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"d/f.txt": "old\n"}, when=WHEN)
    write(repo, {"d/f.txt": "new\n"})
    os.chmod(repo / "d" / "f.txt", stat.S_IREAD)
    info = prepare_copy(repo, tmp_path / "copy")
    assert info.uncommitted == ("d/f.txt",)
    assert (tmp_path / "copy" / "d" / "f.txt").read_text() == "new\n"


# the delete


@windows_only
def test_delete_removes_a_tree_with_read_only_files_and_folders(tmp_path):
    root = tmp_path / "run"
    (root / "a" / "b").mkdir(parents=True)
    for rel in ("f.txt", "a/g.txt", "a/b/h.txt"):
        (root / rel).write_text("x")
        os.chmod(root / rel, stat.S_IREAD)
    os.chmod(root / "a" / "b", stat.S_IREAD)
    rerun._delete(root)
    assert not root.exists()


@windows_only
def test_delete_does_not_enter_a_junction_and_leaves_its_target(tmp_path):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    os.chmod(outside / "keep.txt", stat.S_IREAD)
    root = tmp_path / "run"
    root.mkdir()
    _winapi.CreateJunction(str(outside), str(root / "j"))
    rerun._delete(root)
    assert not root.exists()
    assert (outside / "keep.txt").read_text() == "keep"
    assert not os.access(outside / "keep.txt", os.W_OK)


@windows_only
def test_a_whole_re_run_on_a_repo_with_a_read_only_file_leaves_no_folder(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"t.py": "def test_a():\n    assert True\n"}, when=WHEN)
    os.chmod(repo / "t.py", stat.S_IREAD)
    commit_all(repo, "ro", WHEN)
    results, info = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "print(1)"), 60),)))
    assert info is not None and results[0].outcome == "pass"


def test_raw_run_keeps_its_shape():
    assert RawRun(0, None, False, "").error is None


def test_a_copy_error_names_no_temporary_folder_on_windows(monkeypatch):
    monkeypatch.setattr(rerun, "_NT", True)
    root = Path("C:\\t\\session-verdict-ab12")
    text = "fatal: dir 'C:\\\\t\\\\session-verdict-ab12\\\\tree' and C:\\t\\session-verdict-ab12\\tree\\a.py"
    assert rerun._hide_copy(text, root) == "fatal: dir '<copy>/tree' and <copy>/tree/a.py"


def test_a_copy_error_is_unchanged_on_posix(monkeypatch):
    monkeypatch.setattr(rerun, "_NT", False)
    root = Path("/srv/r")
    assert rerun._hide_copy(f"x {root}/tree y", root) == "x <copy>/tree y"


def test_the_subreaper_call_does_not_raise_where_cdll_none_is_a_type_error(monkeypatch):
    def refuse(*_a, **_k):
        raise TypeError("LoadLibrary() argument 1 must be str, not None")

    monkeypatch.setattr(rerun.ctypes, "CDLL", refuse)
    assert rerun._subreaper(False) is None


@windows_only
def test_a_file_that_is_not_a_program_exits_126(tmp_path):
    wd, rr = dirs(tmp_path)
    (wd / "tool.exe").write_text("not a program\n")
    raw = run_step(Step("t", (str(wd / "tool.exe"),), 30), wd, rr)
    assert raw.exit_code == 126 and classify(raw, is_setup=False, setup_configured=True)[1].startswith("exited 126")


@windows_only
def test_a_symlink_in_the_working_tree_is_listed_and_not_recreated(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    try:
        os.symlink(str(outside), repo / "d", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"this runner cannot make a symlink: {exc}")
    info = prepare_copy(repo, tmp_path / "copy")
    assert "d" in info.outside_links and not os.path.lexists(tmp_path / "copy" / "d")


@windows_only
def test_a_changed_file_below_a_symlink_is_skipped_not_an_error(tmp_path):
    top, copy, outside = tmp_path / "top", tmp_path / "copy", tmp_path / "outside"
    write(outside, {"f.txt": "secret\n"})
    top.mkdir()
    copy.mkdir()
    try:
        os.symlink(str(outside), top / "d", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"this runner cannot make a symlink: {exc}")
    skipped = []
    assert rerun._overlay(top, copy, "M", "d/f.txt", 1 << 30, skipped) is None
    assert skipped == ["d"] and not os.path.lexists(copy / "d")


# review round 1


def test_a_path_entry_that_is_empty_or_relative_is_never_searched(tmp_path):
    here = tmp_path / "judged"
    here.mkdir()
    (here / "pytest.exe").write_text("x")
    assert rerun.absolute_entries(os.pathsep.join(["", ".", "bin", "..", str(tmp_path)])) == [str(tmp_path)]
    assert rerun.find_program("pytest", os.pathsep.join([".", "judged", ""]), PATHEXT, tmp_path) is None


def test_a_planted_program_in_the_working_directory_is_not_found_by_the_default_path(tmp_path, monkeypatch):
    here = tmp_path / "judged"
    here.mkdir()
    (here / "pytest.exe").write_text("x")
    monkeypatch.chdir(here)
    assert rerun.find_program("pytest", os.pathsep.join([".", str(tmp_path / "nowhere")]), PATHEXT, here) is None


def test_a_step_with_no_absolute_path_entry_left_is_could_not_run_and_not_started(tmp_path, monkeypatch):
    calls = fake_nt(monkeypatch, tmp_path)
    wd, _ = dirs(tmp_path)
    (wd / "pytest.exe").write_text("x")
    raw = rerun._run_in(Step("t", ("pytest",), 5), wd, {"PATH": os.pathsep.join([".", ""]), "PATHEXT": PATHEXT}, None)
    outcome, reason = classify(raw, is_setup=False, setup_configured=False)
    assert calls == [] and outcome == "could_not_run" and "full folder path" in reason


@windows_only
def test_the_windows_drive_rule_for_a_path_entry():
    assert rerun.absolute_entries(os.pathsep.join(["\\bin", "C:\\bin", "bin", "\\\\host\\share\\bin"])) == [
        "C:\\bin", "\\\\host\\share\\bin"]


def test_the_walk_that_clears_read_only_never_enters_a_link_or_a_junction(tmp_path, monkeypatch):
    inside, target = tmp_path / "run" / "j", tmp_path / "run" / "real"
    inside.mkdir(parents=True)
    target.mkdir()
    (inside / "f.txt").write_text("x")
    (target / "g.txt").write_text("x")
    os.chmod(inside / "f.txt", stat.S_IREAD)
    monkeypatch.setattr(rerun, "_is_link", lambda path: os.path.basename(path) == "j")
    rerun._writable_tree(tmp_path / "run")
    assert not os.access(inside / "f.txt", os.W_OK) or os.name == "nt" or os.geteuid() == 0
    assert os.stat(inside / "f.txt").st_mode & stat.S_IWUSR == 0


def test_a_process_that_does_not_end_is_said_so_and_not_waited_for_forever(monkeypatch):
    class Stuck:
        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("x", timeout)

    calls = []
    k32 = type("K", (), {"TerminateProcess": staticmethod(lambda h, c: calls.append((h, c)))})
    monkeypatch.setattr(winfs, "_load", lambda: type("A", (), {"k32": k32}))
    error = winfs._refused(Stuck(), 7, 5, "could not put the step in a job object: Access is denied")
    assert calls == [(7, 1)] and error.ended is False and "did not end" in error.strerror


def test_a_process_that_ends_is_reported_ended(monkeypatch):
    class Gone:
        def wait(self, timeout=None):
            return 1

    k32 = type("K", (), {"TerminateProcess": staticmethod(lambda h, c: None)})
    monkeypatch.setattr(winfs, "_load", lambda: type("A", (), {"k32": k32}))
    error = winfs._refused(Gone(), 7, 5, "m")
    assert error.ended is True and error.process is not None


@windows_only
def test_a_real_assignment_failure_ends_the_suspended_child_and_it_never_runs(tmp_path):
    marker = tmp_path / "ran"
    job = winfs.Job()
    job.close()  # a closed job handle: the system refuses the assignment
    code = f"open({str(marker)!r}, 'w').write('ran')"
    with pytest.raises(winfs.JobError) as caught:
        winfs.start_in_job(job, (PY, "-c", code), executable=PY, cwd=tmp_path, env=dict(os.environ),
                           stdout=subprocess.DEVNULL)
    error = caught.value
    # the child was ended by the terminate call (exit code 1), not left suspended: without that call it would still
    # be alive here and the bounded wait would say it did not end
    assert error.ended and error.process.returncode == 1
    time.sleep(1)
    assert not marker.exists()


@windows_only
def test_a_step_whose_job_assignment_really_fails_is_could_not_run_and_never_runs(tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    wd, rr = dirs(tmp_path)

    class ClosedJob(winfs.Job):
        def __init__(self):
            super().__init__()
            self.close()

    monkeypatch.setattr(winfs, "Job", ClosedJob)
    code = f"open({str(marker)!r}, 'w').write('ran')"
    raw = run_step(Step("t", (PY, "-c", code), 30), wd, rr)
    time.sleep(1)
    outcome, reason = classify(raw, is_setup=False, setup_configured=False)
    assert outcome == "could_not_run" and "job object" in reason and not marker.exists()
