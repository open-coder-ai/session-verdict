"""Review R8d: the formatter rule's source decoding, comments, BOM, errors and cost (findings on the AST rule)."""
import json
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo
from test_attribution import T0, T1, T2, T3, shell, timeline
from test_review_r8b import formatted

from session_verdict import attribution as rule
from session_verdict.attribution import attribute


def formatted_bytes(tmp_path, before: bytes, after: bytes, path="a.py"):
    """Like formatted, but the two sides are raw bytes."""
    repo = tmp_path / "repo"
    make_repo(repo, {"keep.txt": "k\n"}, when=T0)
    (repo / path).write_bytes(before)
    commit_all(repo, "before", T0)
    (repo / path).write_bytes(after)
    commit_all(repo, "formatted", T2)
    events = [shell(1, "ruff format .", repo, when=T2), shell(2, "git commit -qam fmt", repo, when=T2)]
    return attribute(repo, timeline(repo, events, first=T1), T3)


@pytest.mark.parametrize(("before", "after"), [
    (b"x='caf\xe9'\n", b"x='caf\xfc'\n"),
    (b"# coding: latin-1\nx='caf\xe9'\n", b"# coding: utf-8\nx='caf\xe9'\n"),
    (b"x='caf\xe9'\n", b"x = 'caf\xe9'\n"),
])
def test_a_source_that_is_not_utf8_is_not_compared(tmp_path, before, after):
    a = formatted_bytes(tmp_path, before, after)
    assert a.uncompared == ("a.py",) and [h.path for h in a.unattributed] == ["a.py"]


@pytest.mark.parametrize(("before", "after"), [
    ("x = 1  # type: ignore\n", "x = 1\n"),
    ("x = 1\n", "x = 1  # noqa\n"),
    ("def f():\n    return 1  # pragma: no cover\n", "def f():\n    return 1  # pragma: no cover x\n"),
    ("#!/usr/bin/python\nx = 1\n", "#!/bin/rm\nx = 1\n"),
    ("# coding: latin-1\nx = 1\n", "# coding: utf-8\nx = 1\n"),
    ("a = 1\nb = 2\n", "a = 1  # note\nb = 2\n"),
])
def test_a_comment_change_is_a_real_edit(tmp_path, before, after):
    a = formatted(tmp_path, before, after, path="a.py")
    assert [h.path for h in a.unattributed] == ["a.py"] and a.uncompared == ()


@pytest.mark.parametrize(("before", "after"), [
    ("#x\ny = 1\n", "# x\ny = 1\n"),
    ("a = 1 # k\n", "a = 1  # k\n"),
])
def test_a_comment_that_only_moves_or_is_respaced_is_formatter_only(tmp_path, before, after):
    a = formatted(tmp_path, before, after, path="a.py")
    assert a.unattributed == () and a.uncompared == ()


def test_a_trailing_comment_that_lands_on_a_line_with_other_tokens_is_not_compared(tmp_path):
    a = formatted(tmp_path, "x = [1,\n  2]  # c   \n", "x = [\n    1,\n    2,\n]  # c\n", path="a.py")
    assert a.uncompared == ("a.py",)


def test_a_bom_on_both_sides_does_not_hide_a_formatting_change(tmp_path):
    a = formatted_bytes(tmp_path, b"\xef\xbb\xbfa = (1, 2)\n", b"\xef\xbb\xbfa = 1, 2\n")
    assert a.unattributed == () and a.uncompared == ()


@pytest.mark.parametrize(("before", "after"), [(b"a = 1\n", b"\xef\xbb\xbfa = 1\n"), (b"\xef\xbb\xbfa = 1\n", b"a = 1\n")])
def test_a_bom_added_or_removed_is_a_real_edit(tmp_path, before, after):
    a = formatted_bytes(tmp_path, before, after)
    assert [h.path for h in a.unattributed] == ["a.py"] and a.uncompared == ()


def test_a_source_too_deep_to_read_is_not_compared_rather_than_a_real_edit(tmp_path):
    deep = "x = " + "+".join(["1"] * 5000) + "\n"
    a = formatted(tmp_path, deep, deep.replace("x = ", "x  =  "), path="a.py")
    assert a.uncompared == ("a.py",)


def test_many_hunks_in_one_file_cost_one_child(tmp_path, monkeypatch):
    before = "".join(f"a{i} = (1, 2)\n" + "pad = 0\n" * 5 for i in range(60))
    after = before.replace("(1, 2)", "1, 2")
    calls = []
    real = rule.subprocess.run
    monkeypatch.setattr(rule.subprocess, "run", lambda cmd, *a, **k: calls.append(cmd) or real(cmd, *a, **k))
    a = formatted(tmp_path, before, after, path="a.py")
    assert a.unattributed == () and sum("ast_compare" in str(c) for c in calls) == 1


def test_files_over_the_cap_are_not_compared(tmp_path, monkeypatch):
    monkeypatch.setattr(rule, "MAX_COMPARE_FILES", 1)
    repo = tmp_path / "repo"
    make_repo(repo, {"a.py": "a = (1, 2)\n", "b.py": "b = (1, 2)\n"}, when=T0)
    (repo / "a.py").write_text("a = 1, 2\n")
    (repo / "b.py").write_text("b = 1, 2\n")
    commit_all(repo, "formatted", T2)
    events = [shell(1, "ruff format .", repo, when=T2), shell(2, "git commit -qam fmt", repo, when=T2)]
    a = attribute(repo, timeline(repo, events, first=T1), T3)
    assert len(a.uncompared) == 1


def test_the_limit_for_compared_files_is_in_the_data():
    assert json.loads(Path(rule.__file__).with_name("data").joinpath("limits.json").read_text())["max_compare_files"] > 0
