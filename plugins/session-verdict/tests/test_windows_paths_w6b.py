"""SV-W6b: asks and risk read Windows paths and line endings through the shell.py helpers.

The helpers read os.name when they are not told, so these tests set it to "nt" (and os.path to ntpath): they run on
every platform, and on Windows they also run for real. The code under test builds no Path while the name is set.
"""
import ntpath
import os
import posixpath

import pytest

from session_verdict.asks import _rel, _test_function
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
