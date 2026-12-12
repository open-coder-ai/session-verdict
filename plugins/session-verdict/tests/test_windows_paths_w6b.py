"""SV-W6b: asks, prohibitions and risk read Windows paths and line endings through the shell_paths helpers.

The helpers read os.name when they are not told, so these tests set it to "nt" (and os.path to ntpath): they run on
every platform, and on Windows they also run for real. The code under test builds no Path while the name is set.
"""
import ntpath
import os
import posixpath

import pytest

from session_verdict.asks import _rel, _test_function
from session_verdict.prohibitions import _matcher
from session_verdict.risk import _keep_real_edits

ROOT = "C:\\dev\\me\\repo"
ROOTS = (ROOT, ROOT)


@pytest.fixture
def windows(monkeypatch):
    """Windows as the code under test sees it: the helpers' os.name, and os.path and os.sep as ntpath has them."""
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(os, "path", ntpath)
    monkeypatch.setattr(os, "sep", "\\")


@pytest.mark.parametrize("path, want", [
    ("C:\\dev\\me\\repo\\src\\a.py", "src/a.py"),
    ("C:/dev/me/repo/src/a.py", "src/a.py"),
    ("C:/dev/me/repo/src\\a.py", "src/a.py"),
    ("/c/dev/me/repo/src/a.py", "src/a.py"),  # a Git Bash spelling of the same file
    ("c:\\dev\\ME\\Repo\\x.py", "x.py"),  # case is folded to compare, the name is kept as written
    ("C:\\dev\\me\\repo", "."),
    ("C:\\dev\\me\\repo\\sub\\..\\a.py", "a.py"),
    ("src\\a.py", "src/a.py"),
    ("src/a.py", "src/a.py"),
    ("a\\..\\b.py", "b.py"),
    # outside the repo
    ("C:\\dev\\me\\repo\\..\\other\\x.py", None),
    ("C:\\dev\\me\\repo\\..\\..\\..\\Windows\\x.py", None),
    ("D:\\dev\\me\\repo\\x.py", None),  # another drive
    ("/d/dev/me/repo/x.py", None),
    ("C:\\dev\\me\\repo2\\x.py", None),  # a sibling that shares the name as a prefix
    ("\\\\srv\\share\\dev\\me\\repo\\x.py", None),  # a UNC path
    ("C:x.py", None),  # a drive with no root names no place here
    ("..\\x.py", None),
    ("..", None),
    ("sub\\..\\..\\x.py", None),
    ("/etc/passwd", None),
])
def test_rel_reads_a_windows_path_in_any_spelling(windows, path, want):
    assert _rel(path, ROOTS) == want


@pytest.fixture
def posix(monkeypatch):
    """POSIX as the code under test sees it, whatever runs the tests."""
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(os, "path", posixpath)
    monkeypatch.setattr(os, "sep", "/")


def test_rel_off_windows_is_the_posix_reading(posix):
    assert _rel("/r/repo/src/a.py", ("/r/repo",)) == "src/a.py"
    assert _rel("/r/repo/../x.py", ("/r/repo",)) is None
    assert _rel("C:\\dev\\me\\repo\\a.py", ("/r/repo",)) == "C:\\dev\\me\\repo\\a.py"  # a name, relative to the repo
    assert _rel("/r/repo", ("/r/repo",)) == "."


@pytest.mark.parametrize("test_id, ok", [
    ("tests/test_a.py::test_x", True),
    ("tests\\test_a.py::test_x", False),  # pytest names an id with `/`, so a backslash name is no test file
    ("..\\tests\\test_a.py::test_x", False),
    ("tests\\..\\..\\test_a.py::test_x", False),
    ("C:\\other\\tests\\test_a.py::test_x", False),
    ("/c/other/tests/test_a.py::test_x", False),
])
def test_a_cited_test_file_stays_inside_the_repo(windows, test_id, ok):
    assert _escapes(test_id) is not ok


def _escapes(test_id: str) -> bool:
    """Whether _test_function refuses the file before it reads anything: it reads nothing for a path it refuses."""
    class Top:
        reads = 0

        def __str__(self):
            return "/c/dev/me/repo"

        def __truediv__(self, other):
            Top.reads += 1
            raise AssertionError("read")

    try:
        return _test_function(Top(), test_id) is None and Top.reads == 0
    except AssertionError:
        return False


def test_line_endings_alone_are_no_edit_on_windows():
    added = [("a\r", 1), ("b\r", 2), ("new\r", 3)]
    removed = ["a", "b"]
    assert _keep_real_edits(added, removed, windows=True) == ([("new\r", 3)], [])
    assert _keep_real_edits([("a\r", 1)], ["a"], windows=True) == ([], [])


def test_a_changed_line_is_still_an_edit_on_windows():
    assert _keep_real_edits([("a2\r", 1), ("b\r", 2)], ["a", "b"], windows=True) == ([("a2\r", 1)], ["a"])


def test_line_endings_are_not_read_off_windows():
    added, removed = [("a\r", 1)], ["a"]
    assert _keep_real_edits(added, removed, windows=False) == (added, removed)


CWD = "C:\\w\\repo"


@pytest.mark.parametrize("token, path, want", [
    ("docs/reference.md", "C:\\w\\repo\\docs\\reference.md", True),
    ("docs/reference.md", "/c/w/repo/docs/reference.md", True),
    ("docs/reference.md", "C:/w/repo/DOCS/Reference.md", True),
    ("docs/reference.md", "C:\\w\\repo\\docs\\other.md", False),
    ("src/", "C:\\w\\repo\\src\\a\\b.py", True),
    ("src/", "C:\\w\\repo\\srcx\\a.py", False),
    ("src/", "C:\\w\\repo\\..\\repo\\src\\a.py", True),
    ("src/", "C:\\w\\other\\src\\a.py", None),  # outside the session's folder: not compared
    ("src/", "D:\\w\\repo\\src\\a.py", None),
    ("src/", "\\\\srv\\share\\w\\repo\\src\\a.py", None),
    ("chock.lock", "C:\\w\\repo\\sub\\CHOCK.LOCK", True),
    ("chock.lock", "C:\\w\\repo\\sub\\chock.lock.bak", False),
    ("C:/w/repo/src", "C:\\w\\repo\\src\\a.py", True),  # an absolute token
    ("/c/w/repo/src", "C:\\w\\repo\\src\\a.py", True),
    ("C:/w/repo/src", "C:\\w\\repo\\srcx\\a.py", False),
])
def test_a_named_path_is_matched_in_any_spelling_of_it(windows, token, path, want):
    assert _matcher(token, CWD)(path) is want


def test_a_relative_token_with_no_folder_matches_a_trailing_part_of_a_windows_path(windows):
    match = _matcher("docs/reference.md", None)
    assert match("C:\\w\\repo\\docs\\reference.md") is True
    assert match("C:\\w\\repo\\docs\\other.md") is False


def test_a_matcher_off_windows_is_unchanged(posix):
    match = _matcher("docs/reference.md", "/w/repo")
    assert match("/w/repo/docs/reference.md") is True
    assert match("/w/repo/docs/other.md") is False
    assert match("/elsewhere/docs/reference.md") is None
    assert _matcher("/w/repo/src", "/w/repo")("/w/repo/src/a.py") is True
