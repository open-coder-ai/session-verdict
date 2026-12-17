"""Paths a command writes that the shell reader gives no write for: git apply, patch, perl -i, git checkout and more."""
import pytest

from session_verdict.command_writes import command_writes, is_patch_file, patch_operands, patch_targets, wants_patch

PATCH = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
TWO = PATCH + "--- a/lib/util.py\n+++ b/lib/util.py\n@@ -1 +1 @@\n-y\n+z\n"
GONE = "--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
NEW = "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+x\n"


@pytest.mark.parametrize("text, strip, want", [
    (PATCH, 1, ["app.py"]),
    (TWO, 1, ["app.py", "lib/util.py"]),
    (PATCH, 0, ["b/app.py"]),
    (PATCH, None, ["b/app.py", "app.py"]),  # patch without -p: either spelling
    (GONE, 1, ["old.py"]),  # a deletion names its path on the --- line
    (NEW, 1, ["new.py"]),
    ("no diff here", 1, []),
])
def test_patch_targets(text, strip, want):
    assert patch_targets(text, strip) == want


@pytest.mark.parametrize("argv, patch, want", [
    (("git", "apply", "fix.patch"), PATCH, ["/r/app.py"]),
    (("git", "apply", "-p2", "fix.patch"), TWO, ["/r/util.py"]),
    (("git", "-C", "sub", "apply", "fix.patch"), PATCH, ["/r/sub/app.py"]),
    (("patch", "-p1"), PATCH, ["/r/app.py"]),
    (("patch", "app.py", "fix.diff"), None, ["/r/app.py"]),
    (("patch", "-i", "fix.diff"), PATCH, ["/r/b/app.py", "/r/app.py"]),
    (("perl", "-pi", "-e", "s/a/b/", "app.py", "b.py"), None, ["/r/app.py", "/r/b.py"]),
    (("perl", "-i.bak", "-pe", "s/a/b/", "app.py"), None, ["/r/app.py"]),
    (("perl", "-p", "-i", "-e", "s/a/b/", "app.py"), None, ["/r/app.py"]),
    (("perl", "-i", "fix.pl", "app.py"), None, ["/r/app.py"]),
    (("git", "checkout", "feature", "--", "app.py"), None, ["/r/app.py"]),
    (("git", "checkout", "--", "a.py", "b.py"), None, ["/r/a.py", "/r/b.py"]),
    (("git", "restore", "--source=HEAD~1", "app.py"), None, ["/r/app.py"]),
    (("git", "restore", "-s", "main", "--", "app.py"), None, ["/r/app.py"]),
    (("git", "restore", "--staged", "--worktree", "app.py"), None, ["/r/app.py"]),
    (("touch", "-d", "yesterday", "a.py"), None, ["/r/a.py"]),
    (("truncate", "-s", "0", "a.log"), None, ["/r/a.log"]),
    (("dd", "if=/dev/zero", "of=blob.bin", "count=1"), None, ["/r/blob.bin"]),
    (("curl", "-fsSLo", "out.txt", "http://example.invalid/x"), None, ["/r/out.txt"]),
    (("curl", "--output", "out.txt", "http://example.invalid/x"), None, ["/r/out.txt"]),
    (("wget", "-O", "x.bin", "http://example.invalid/x"), None, ["/r/x.bin"]),
])
def test_what_is_written(argv, patch, want):
    assert command_writes(argv, "/r", patch) == want


@pytest.mark.parametrize("argv", [
    ("git", "checkout", "main"),  # a branch switch names no path
    ("git", "checkout", "-b", "topic"),
    ("git", "checkout", "--", "."),  # every path: not a path the record can name
    ("git", "restore", "--staged", "app.py"),  # the index only
    ("git", "apply", "--check", "fix.patch"),
    ("git", "apply", "--stat", "fix.patch"),
    ("git", "apply", "--cached", "fix.patch"),
    ("git", "status"),
    ("perl", "-e", "print 1", "app.py"),  # not in place
    ("perl", "script.pl", "app.py"),
    ("curl", "http://example.invalid/x"),
    ("curl", "-o", "-", "http://example.invalid/x"),  # to stdout
    ("wget", "-O-", "http://example.invalid/x"),
    ("ls", "app.py"),
    ("python3", "gen.py"),  # a script: what it writes is not on the page
    (),
])
def test_what_is_not_a_write(argv):
    assert command_writes(argv, "/r", PATCH) == []


def test_a_patch_with_no_known_text_names_no_path():
    assert command_writes(("git", "apply", "fix.patch"), "/r", None) == []
    assert command_writes(("patch", "-p1"), "/r", None) == []


def test_no_folder_no_path():
    assert command_writes(("touch", "a.py"), None) == []


def test_wants_a_patch_and_its_files():
    assert wants_patch(("git", "apply", "fix.patch")) and wants_patch(("patch", "-p1"))
    assert not wants_patch(("git", "apply", "--check", "fix.patch")) and not wants_patch(("git", "status"))
    assert patch_operands(("git", "apply", "-p2", "a.patch", "b.patch")) == ["a.patch", "b.patch"]
    assert patch_operands(("patch", "-p1", "-i", "fix.diff")) == ["fix.diff"]
    assert patch_operands(("patch", "app.py", "fix.diff")) == ["fix.diff"]
    assert is_patch_file("x/fix.patch") and is_patch_file("fix.diff") and not is_patch_file("app.py")
