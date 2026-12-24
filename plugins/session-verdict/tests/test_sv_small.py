"""Small repairs for 0.2.91: the start record asks git less often, a junction above a flagged file is not followed,
and a system Python named by its full Windows path clears a failure."""
import os
import stat
import subprocess

import pytest
from test_sv_runs import PASS, RED, level
from test_winfs import junction

from session_verdict import attribution, basefile, gitrepo, shell_paths
from session_verdict.model import Level

posix_only = pytest.mark.skipif(os.name == "nt", reason="a folder name with a line break cannot be made on Windows")
windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows: a junction")


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=a", "-c", "user.email=a@example.invalid", *args],
                          check=True, capture_output=True, text=True)
    return done.stdout.strip()


def project(folder):
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    (folder / "f").write_text("x\n", encoding="utf-8")
    git(folder, "add", "f")
    git(folder, "commit", "-q", "-m", "x")
    return folder


def entry(folder):
    return basefile._repo_entry(folder, basefile._Clock(60))


# -- the start record ------------------------------------------------------------------------------------------------

def test_the_start_record_of_a_project_starts_git_four_times(tmp_path, monkeypatch):
    repo = project(tmp_path / "repo")
    started, real = [], gitrepo._run
    monkeypatch.setattr(gitrepo, "_run", lambda argv, *rest: started.append(argv) or real(argv, *rest))
    gitrepo._GIT_VERSION.clear()  # a hook is a new process, so the version is asked
    found, note = entry(repo)
    assert note is None and found["branch"] == "main" and found["reflog_count"] == 1 and found["dirty"] is False
    assert [argv[1] if argv[1] == "--version" else argv[2] for argv in started] == [
        "--version", "rev-parse", "rev-list", "status"]


@pytest.mark.parametrize("name, branch", [("detached", None), ("a tag named as the branch", "heads/main"),
                                          ("a branch with a slash", "a/b")])
def test_the_recorded_head_and_branch(tmp_path, name, branch):
    repo = project(tmp_path / "repo")
    if name == "detached":
        git(repo, "checkout", "-q", "--detach")
    elif name == "a branch with a slash":
        git(repo, "checkout", "-q", "-b", "a/b")
    else:
        git(repo, "tag", "main")
    found, note = entry(repo)
    assert (note, found["branch"], found["head"]) == (None, branch, git(repo, "rev-parse", "HEAD"))
    assert found["top"] == os.path.realpath(repo) and found["git_common_dir"] == os.path.realpath(repo / ".git")


def test_why_a_folder_has_no_entry(tmp_path):
    (tmp_path / "plain").mkdir()
    (tmp_path / "new").mkdir()
    git(tmp_path / "new", "init", "-q")
    repo = project(tmp_path / "repo")
    assert entry(tmp_path / "plain") == (None, basefile.NOTE_NOT_REPO)
    assert entry(repo / ".git") == (None, basefile.NOTE_NOT_REPO)
    assert entry(tmp_path / "new") == (None, basefile.NOTE_NO_COMMITS)


@posix_only
def test_a_project_folder_with_a_line_break_in_its_name_is_still_recorded(tmp_path):
    repo = project(tmp_path / "two\nlines")
    found, note = entry(repo)
    assert note is None and found["top"] == os.path.realpath(repo) and found["branch"] == "main"


# -- a junction above a flagged file ---------------------------------------------------------------------------------

def flagged_file(tmp_path, content: str):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "f").write_text(content, encoding="utf-8")
    return gitrepo.Flagged("100644", "0" * 40, "sub/f", False)


@pytest.mark.parametrize("tag, unread", [(0xA0000003, ["sub/f"]), (0xA000000C, ["sub/f"]), (0x9000001A, [])],
                         ids=["junction", "symlink", "cloud placeholder"])
def test_a_flagged_file_below_another_place_is_not_compared(tmp_path, monkeypatch, tag, unread):
    """Windows reports a junction as a folder; only the reparse tag, played here, tells it from one."""
    flagged = flagged_file(tmp_path, "changed\n")
    real = os.lstat

    class Tagged:
        st_mode, st_reparse_tag = stat.S_IFDIR | 0o755, tag

    monkeypatch.setattr(os, "lstat", lambda p, **k: Tagged() if str(p) == str(tmp_path / "sub") else real(p, **k))
    differ, not_compared = attribution._hidden_differences(tmp_path, str(tmp_path), [flagged])
    assert not_compared == unread and differ == ([] if unread else ["sub/f"])


@windows_only
def test_a_flagged_file_below_a_real_junction_is_not_compared(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "f").write_text("elsewhere\n", encoding="utf-8")
    junction(repo / "sub", tmp_path / "other")
    flagged = gitrepo.Flagged("100644", "0" * 40, "sub/f", False)
    assert attribution._hidden_differences(repo, str(repo), [flagged]) == ([], ["sub/f"])


# -- a system Python by its full Windows path ------------------------------------------------------------------------

@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(shell_paths, "_on_windows", lambda given: True if given is None else given)


def after_a_failure(tmp_path, green, *between):
    red = "python -m pytest -q" if " -m " in green else "pytest -q"
    return level(tmp_path, [(red, RED, 1), *between, (green, PASS, 0)])


@pytest.mark.parametrize("green", [
    "C:/Python312/python.exe -m pytest -q",
    "c:/python312/Scripts/pytest.exe -q",
    "'C:/Program Files/Python312/python.exe' -m pytest -q",
    "'C:/Program Files (x86)/Python311-32/python.exe' -m pytest -q",
    "'C:/Users/Sample User/AppData/Local/Programs/Python/Python312/python.exe' -m pytest -q",
    "'C:/Users/Sample User/AppData/Local/Programs/Python/Launcher/py.exe' -m pytest -q",
    "C:/Windows/py.exe -m pytest -q",
    "C:/hostedtoolcache/windows/Python/3.12.1/x64/python.exe -m pytest -q",
    "/c/Python312/python.exe -m pytest -q",
])
def test_a_pass_from_a_windows_python_folder_clears_a_failure(tmp_path, windows, green):
    assert after_a_failure(tmp_path, green) is Level.IN_SESSION


@pytest.mark.parametrize("green", [
    "C:/Temp/Python312/python.exe -m pytest -q",
    "'C:/Users/Sample User/Downloads/python.exe' -m pytest -q",
    "C:/Python312/other/python.exe -m pytest -q",
    "C:/Python312/../Temp/python.exe -m pytest -q",
])
def test_a_pass_from_any_other_windows_folder_clears_nothing(tmp_path, windows, green):
    assert after_a_failure(tmp_path, green) is Level.CANT_TELL


@pytest.mark.parametrize("write", [
    "cp fake C:/Python312/python.exe", "cp fake c:/PYTHON312/python.exe", "cp fake /c/Python312/python.exe",
    "echo x > C:/Python312/python.exe",
])
def test_a_windows_python_folder_the_session_wrote_to_clears_nothing(tmp_path, windows, write):
    green = "C:/Python312/python.exe -m pytest -q"
    assert after_a_failure(tmp_path, green, (write, "", 0)) is Level.CANT_TELL
