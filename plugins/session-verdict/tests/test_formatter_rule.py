"""Tests for the formatter rule (design 5.8): a .py rewrite is formatter-only when both sides parse to one AST."""

import pytest

from session_verdict import attribution as rule
from session_verdict.gitrepo import Hunk


def same(old, new, path="m.py"):
    """_same_tree for a hunk that replaces the whole of old with new."""
    removed, added = tuple(old.rstrip("\n").split("\n")), tuple(new.rstrip("\n").split("\n"))
    new = new.rstrip("\n") + "\n"
    return rule._same_tree(Hunk(path, 1, len(removed), 1, len(added), removed, added), new)


@pytest.mark.parametrize(("old", "new"), [
    ("x = (a + b)\n", "x = a + b\n"), ("s = 'a b'\n", 's = "a b"\n'), ('s = """doc"""\n', "s = '''doc'''\n"),
    ("r = 0xff\n", "r = 0xFF\n"), ("n = 1_000\n", "n = 1000\n"), ("e = 1e3\n", "e = 1000.0\n"),
    ("a = ((1, 2))\n", "a = (1, 2)\n"), ("f(a, b,)\n", "f(a, b)\n"), ("q()\n(a, b) = z\n", "q()\na, b = z\n"),
    ("[x for (a, b) in z]\n", "[x for a, b in z]\n"),
    ("def f(xs: List[int]):\n    pass\n", "def f(\n    xs: List[int],\n):\n    pass\n"),
    ("a = 1\nb = 2\n", "a = 1\n\n\nb = 2\n")])
def test_a_rewrite_with_one_ast_is_the_same_tree(old, new):
    assert same(old, new) is True


@pytest.mark.parametrize(("old", "new"), [
    ("x = a\n", "x = b\n"), ("ok = x > y\n", "ok = x < y\n"), ("s = 'a'\n", "s = 'b'\n"), ("n = 3\n", "n = 0\n"),
    ("x = 0x10\n", "x = 17\n"), ("a = {'b': 1}\n", "a = {b: 1}\n"), ("x = f'{a}'\n", "x = f'{b}'\n"),
    ("v = max(10, +2)\n", "v = max(10 + 2)\n"), ("check(x)\n", "# check(x)\n"), ("x = await (a, b)\n", "x = await a, b\n"), ("del (a, b)\n", "del a, b\n"),
    ("import json\n", "import pickle as json\n"), ("import sys\nimport os\n", "import os\nimport sys\n"),
    ("def f():\n    '''a'''\n", "def f():\n    '''b'''\n"), ("a = 1\n", "a = (\n"), ("x = 1\n", "x = 1 +\n")])
def test_a_rewrite_with_another_ast_or_none_is_not_the_same_tree(old, new):
    assert same(old, new) is False


@pytest.mark.parametrize("path", [".ts", ".js", ".go", ".rs", ".json", ".md", ".css", ".ipynb", ".yaml", ""])
def test_a_file_that_is_not_python_is_never_compared(path):
    assert same("x = 1\n", "x = 1\n\n", "m" + path) is None


@pytest.mark.parametrize("path", [".py", ".pyi"])
def test_python_and_stub_files_are_compared(path):
    assert same("x = (1)\n", "x = 1\n", "m" + path) is True


def test_a_file_over_the_size_cap_is_not_compared(monkeypatch):
    monkeypatch.setattr(rule, "MAX_COMPARE_BYTES", 5)
    assert same("x = (1)\n", "x = 1\n") is None


def test_a_hunk_that_is_not_what_the_file_holds_is_not_the_same_tree():
    hunk = Hunk("m.py", 1, 1, 1, 1, ("x = (1)",), ("x = 1",))
    assert rule._same_tree(hunk, "x = 2\n") is False


def test_a_hunk_that_deletes_lines_is_compared_at_its_place():
    gone = Hunk("m.py", 1, 2, 1, 0, ("", ""), ())
    assert rule._same_tree(gone, "x = 1\ny = 2\n") is True
    dropped = Hunk("m.py", 2, 1, 1, 0, ("y = 2",), ())
    assert rule._same_tree(dropped, "x = 1\n") is False


@pytest.mark.parametrize("source", ["x = " + "(" * 400 + "1" + ")" * 400 + "\n", "x = 1\0\n"])
def test_source_the_parser_refuses_or_cannot_hold_is_a_real_edit(source):
    hunk = Hunk("m.py", 1, 1, 1, 1, ("x = 1",), tuple(source.split("\n")[:-1]))
    assert rule._same_tree(hunk, source) is False


def test_source_too_deep_to_read_is_not_compared():
    source = "x = " + "-" * 100000 + "1\n"
    assert rule._same_tree(Hunk("m.py", 1, 1, 1, 1, ("x = 1",), (source.rstrip("\n"),)), source) is None
