"""PR 11 security review S2: every read of a repo or working-tree file is lstat-checked, link-free and capped."""
import os
import signal
import threading

import pytest
from gitfix import make_repo, run, write

from session_verdict import records
from session_verdict.attribution import _text_now
from session_verdict.gitrepo import config_guard, hunks_since

WHEN = "2026-12-01T09:00:00Z"
UNREADABLE = "<unreadable config>"


@pytest.fixture(autouse=True)
def alarm():
    """Fail a read that blocks (a FIFO with no writer) after 20 s instead of hanging the suite."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "SIGALRM"):
        yield  # no SIGALRM on Windows; the reads that could block there (FIFOs) do not exist on it
        return

    def fire(*_):
        raise AssertionError("the read blocked")

    old = signal.signal(signal.SIGALRM, fire)
    signal.alarm(20)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, old)


def sparse(path, size):
    """A sparse file of this apparent size."""
    with open(path, "wb") as f:
        f.truncate(size)


def test_a_regular_file_is_read(tmp_path):
    (tmp_path / "f").write_bytes(b"abc")
    assert records.read_repo_file(tmp_path / "f") == b"abc"


def test_a_file_exactly_at_the_cap_is_read_and_one_over_is_not(tmp_path):
    (tmp_path / "f").write_bytes(b"x" * 10)
    assert records.read_repo_file(tmp_path / "f", 10) == b"x" * 10
    assert records.read_repo_file(tmp_path / "f", 9) is None


def test_the_cap_comes_from_the_limits_file_and_a_patched_one_applies(tmp_path, monkeypatch):
    assert records.MAX_REPO_FILE_BYTES == records._LIMITS["max_repo_file_bytes"]
    (tmp_path / "f").write_bytes(b"x" * 100)
    monkeypatch.setattr(records, "MAX_REPO_FILE_BYTES", 50)
    assert records.read_repo_file(tmp_path / "f") is None


def test_a_sparse_file_over_the_cap_is_unreadable_and_not_read(tmp_path):
    sparse(tmp_path / "big", 6 * 1024**3)
    assert records.read_repo_file(tmp_path / "big") is None


def test_links_directories_and_missing_files_are_unreadable(tmp_path):
    (tmp_path / "real").write_bytes(b"abc")
    os.symlink("real", tmp_path / "link")
    (tmp_path / "d").mkdir()
    assert records.read_repo_file(tmp_path / "link") is None
    assert records.read_repo_file(tmp_path / "d") is None
    assert records.read_repo_file(tmp_path / "none") is None


def test_a_symlink_to_dev_zero_is_unreadable(tmp_path):
    os.symlink("/dev/zero", tmp_path / "z")
    assert records.read_repo_file(tmp_path / "z") is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_a_fifo_and_a_symlink_to_a_fifo_are_unreadable_and_do_not_hang(tmp_path):
    os.mkfifo(tmp_path / "fifo")
    os.symlink("fifo", tmp_path / "link")
    assert records.read_repo_file(tmp_path / "fifo") is None
    assert records.read_repo_file(tmp_path / "link") is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_the_working_copy_text_of_a_link_to_dev_zero_or_a_fifo_is_nothing(tmp_path):
    os.symlink("/dev/zero", tmp_path / "z.py")
    os.mkfifo(tmp_path / "fifo")
    os.symlink("fifo", tmp_path / "f.py")
    assert _text_now(str(tmp_path), "z.py") == ""
    assert _text_now(str(tmp_path), "f.py") == ""


def test_the_working_copy_text_of_a_file_over_the_cap_is_nothing(tmp_path, monkeypatch):
    sparse(tmp_path / "big.py", 4096)
    (tmp_path / "ok.py").write_bytes(b"x = 1\n")  # no \n to \r\n on Windows
    monkeypatch.setattr(records, "MAX_REPO_FILE_BYTES", 1024)
    assert _text_now(str(tmp_path), "big.py") == ""
    assert _text_now(str(tmp_path), "ok.py") == "x = 1\n"


def test_an_untracked_file_over_the_cap_is_a_changed_file_with_no_lines_and_no_crash(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    head = make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    sparse(repo / "big.bin", 1 << 22)
    write(repo, {"small.txt": "s\n"})
    monkeypatch.setattr(records, "MAX_REPO_FILE_BYTES", 1024)
    hunks = {h.path: h for h in hunks_since(repo, head)}
    assert hunks["big.bin"].added == () and hunks["big.bin"].new_lines == 0
    assert hunks["small.txt"].added == ("s",)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_an_untracked_link_to_dev_zero_or_a_fifo_is_its_target_text_never_followed(tmp_path):
    repo = tmp_path / "repo"
    head = make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    os.symlink("/dev/zero", repo / "z")
    os.mkfifo(repo / "fifo")
    os.symlink("fifo", repo / "lf")
    hunks = {h.path: h for h in hunks_since(repo, head)}
    assert hunks["z"].added == ("/dev/zero",) and hunks["lf"].added == ("fifo",)


def test_a_git_config_over_the_cap_is_unreadable_not_a_crash(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    with open(repo / ".git" / "config", "ab") as f:
        f.truncate(1 << 22)
    monkeypatch.setattr(records, "MAX_REPO_FILE_BYTES", 1024)
    assert config_guard(repo) == UNREADABLE


def test_a_git_config_that_is_a_link_is_unreadable(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    (repo / ".git" / "config").rename(repo / "elsewhere")
    os.symlink("../elsewhere", repo / ".git" / "config")
    assert config_guard(repo) == UNREADABLE


def test_a_git_config_that_links_to_dev_zero_is_unreadable_not_a_crash(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    (repo / ".git" / "config").unlink()
    os.symlink("/dev/zero", repo / ".git" / "config")
    assert config_guard(repo) == UNREADABLE


def test_git_still_reads_a_normal_repo(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    assert config_guard(repo) is None
    assert run(repo, "rev-parse", "--is-inside-work-tree").strip() == "true"
