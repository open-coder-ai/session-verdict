"""Review group C items 9 and 12: the state folder, and git 2.32 or later."""
import os
import stat

import pytest
from gitfix import sha
from review_c import (
    check_main,
    done_session,
    repo_with,
    state,
)

from session_verdict import gitrepo


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return home



# item 9: the state folder

def test_a_symlinked_state_folder_is_refused(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "state").mkdir()
    os.symlink(elsewhere, tmp_path / "state" / "session-verdict")
    assert check_main(repo) == 2
    assert "symlink" in capsys.readouterr().err and list(elsewhere.iterdir()) == []


def test_a_symlinked_session_folder_is_refused(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "state" / "session-verdict").mkdir(parents=True)
    os.symlink(elsewhere, state(tmp_path))
    assert check_main(repo) == 2
    assert "symlink" in capsys.readouterr().err and list(elsewhere.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="stubs os.getuid, which has no meaning on Windows; the owner SID check is tested with a stub token in test_winfs.py")
def test_a_state_folder_owned_by_someone_else_is_refused(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    (tmp_path / "state" / "session-verdict").mkdir(parents=True)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)
    assert check_main(repo) == 2
    assert "not owned" in capsys.readouterr().err
    assert not state(tmp_path).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits; on Windows the owner check is the property (test_winfs.py)")
def test_state_folders_are_made_0700_and_files_0600(tmp_path):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    assert check_main(repo) == 0
    for folder in (tmp_path / "state" / "session-verdict", state(tmp_path)):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    for name in ("session-verdict-report.html", "record.json", "run-info.json"):
        assert stat.S_IMODE((state(tmp_path) / name).stat().st_mode) == 0o600


def test_an_explicit_out_folder_writes_no_file_through_a_link(tmp_path):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    out = tmp_path / "out"
    out.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep\n")
    os.symlink(victim, out / "run-info.json")
    assert check_main(repo, "--out", str(out)) == 0
    assert victim.read_text() == "keep\n" and not os.path.islink(out / "run-info.json")


# item 12: git 2.32 or later

def fake_git(tmp_path, monkeypatch, version):
    """A git on PATH that only answers --version, and logs each call."""
    if os.name == "nt":
        pytest.skip("a #!/bin/sh script named git cannot be started by CreateProcess; the version rule is read from "
                    "git's own output and is tested on POSIX (no Windows shim is planned)")
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    log = tmp_path / "git-calls.log"
    script = bin_dir / "git"
    script.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\necho 'git version {version}'\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    gitrepo._GIT_VERSION.clear()
    return log


@pytest.mark.parametrize("version", ["2.31.1", "2.9.5", "1.8.3.1", "2.30.2 (Apple Git-130)"])
def test_old_git_is_refused_with_a_clear_message(tmp_path, monkeypatch, capsys, version):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    base = sha(repo)
    log = fake_git(tmp_path, monkeypatch, version)
    assert check_main(repo, base=base) == 2
    err = capsys.readouterr().err.strip()
    assert len(err.splitlines()) == 1 and version.split()[0] in err and "2.32" in err
    assert log.read_text().splitlines() == ["--version"]
    assert not state(tmp_path).exists()


@pytest.mark.parametrize("version", ["2.32.0", "2.43.0", "2.50.1 (Apple Git-155)", "3.0.0", "10.1.0"])
def test_git_2_32_or_later_passes_the_version_check(tmp_path, monkeypatch, version):
    fake_git(tmp_path, monkeypatch, version)
    gitrepo.require_git()


def test_the_version_is_read_once(tmp_path, monkeypatch):
    log = fake_git(tmp_path, monkeypatch, "2.40.0")
    gitrepo.require_git()
    gitrepo.require_git()
    assert log.read_text().splitlines() == ["--version"]


def test_an_unreadable_version_is_not_refused(tmp_path, monkeypatch):
    fake_git(tmp_path, monkeypatch, "banana")
    gitrepo.require_git()


