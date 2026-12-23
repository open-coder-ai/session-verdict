"""PR 11 security, state root: a link only in an ancestor; none at or below the root; resolved once; checked on the target."""
import os

import pytest
from review_c import SID, check_main, done_session, repo_with

from session_verdict import cli
from session_verdict.cli import UsageError


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the Claude config folder and the state root in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def ready(tmp_path):
    """A repo and a finished session in it."""
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    return repo


def test_a_link_in_an_ancestor_of_the_state_root_still_works(tmp_path, monkeypatch):
    repo = ready(tmp_path)
    real = tmp_path / "dotfiles"
    real.mkdir(mode=0o700)
    os.symlink(real, tmp_path / "alias")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "alias" / "state"))
    assert check_main(repo) == 0
    assert (real / "state" / "session-verdict" / SID / "session-verdict-report.html").is_file()


def test_a_link_at_the_state_root_is_refused(tmp_path, capsys):
    repo = ready(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    os.symlink(elsewhere, tmp_path / "state")
    assert check_main(repo) == 2
    assert "symlink" in capsys.readouterr().err and list(elsewhere.iterdir()) == []


def test_a_link_below_the_state_root_is_refused(tmp_path, capsys):
    repo = ready(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (tmp_path / "state").mkdir(mode=0o700)
    os.symlink(elsewhere, tmp_path / "state" / "session-verdict")
    assert check_main(repo) == 2
    assert "symlink" in capsys.readouterr().err and list(elsewhere.iterdir()) == []


def test_a_link_for_the_session_folder_is_refused(tmp_path, capsys):
    repo = ready(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (tmp_path / "state" / "session-verdict").mkdir(parents=True, mode=0o700)
    os.symlink(elsewhere, tmp_path / "state" / "session-verdict" / SID)
    assert check_main(repo) == 2
    assert "symlink" in capsys.readouterr().err and list(elsewhere.iterdir()) == []


def test_a_state_root_that_resolves_inside_the_repo_is_refused(tmp_path, monkeypatch, capsys):
    repo = ready(tmp_path)
    os.symlink(repo, tmp_path / "alias")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "alias" / "state"))
    assert check_main(repo) == 2
    assert "inside the repo" in capsys.readouterr().err and not (repo / "state").exists()


@pytest.mark.skipif(os.name == "nt", reason="stubs os.getuid, which has no meaning on Windows; the owner SID check is tested with a stub token in test_winfs.py")
def test_a_state_root_owned_by_someone_else_is_refused(tmp_path, monkeypatch, capsys):
    repo = ready(tmp_path)
    (tmp_path / "state").mkdir(mode=0o700)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)
    assert check_main(repo) == 2
    assert "not owned" in capsys.readouterr().err and list((tmp_path / "state").iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="the access-list check of 'writable by others' is SV-W4; mode bits mean nothing on Windows")
@pytest.mark.parametrize("mode", [0o707, 0o777, 0o702])
def test_a_state_root_writable_by_others_is_refused(tmp_path, capsys, mode):
    repo = ready(tmp_path)
    (tmp_path / "state").mkdir()
    os.chmod(tmp_path / "state", mode)
    assert check_main(repo) == 2
    assert "by others" in capsys.readouterr().err and list((tmp_path / "state").iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="renames the open root, which Windows refuses while it is held; tested in test_winfs.py")
def test_a_swap_of_the_state_root_after_the_check_does_nothing(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    root = tmp_path / "state"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    fd = cli._open_state_root(root, repo)
    try:
        os.rename(root, tmp_path / "moved")
        os.symlink(elsewhere, root)
        folder = cli._open_state(fd, root, ("session-verdict", SID))
        os.close(folder)
    finally:
        os.close(fd)
    assert list(elsewhere.iterdir()) == []
    assert (tmp_path / "moved" / "session-verdict" / SID).is_dir()


def test_open_state_root_refuses_the_filesystem_root(tmp_path):
    with pytest.raises(UsageError):
        cli._open_state_root(type(tmp_path)("/"), tmp_path)
