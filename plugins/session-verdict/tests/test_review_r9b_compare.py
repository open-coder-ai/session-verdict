"""Review R9b points 5, 6 and 8: the compare child is linear and per-file bounded; unparsable both sides is not compared."""
import importlib.util
import os
import time

import pytest
from gitfix import commit_all, make_repo, write
from test_attribution import T0, T1, T2, T3, shell, timeline
from test_formatter_rule import same
from test_review_b_base import isolated  # noqa: F401

from session_verdict import attribution as rule
from session_verdict import records
from session_verdict.attribution import attribute
from session_verdict.gitrepo import Hunk

SAME = [["a = (1)\n", "a = 1\n"], ["s = 'a'\n", 's = "a"\n'], ["f(a,)\n", "f(a)\n"]]
DIFFER = [["a = 1\n", "a = 2\n"], ["x = f(a)\n", "x = g(a)\n"]]


def one_line(kb):
    """A Python file of about kb KiB that is one data literal on one line."""
    return "x=[" + ",".join(["1"] * (kb * 1024 // 2)) + "]\n"


def _judge_module():
    """The compare script loaded in this process, so its judge runs without spawning an interpreter."""
    spec = importlib.util.spec_from_file_location("ast_compare_inproc", rule._COMPARE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cpu(judge, src):
    """Best of three CPU seconds for one same-file compare."""
    best = None
    for _ in range(3):
        started = time.process_time()
        assert judge(src, src) == "same"
        took = time.process_time() - started
        best = took if best is None else min(best, took)
    return best


def test_a_one_line_file_is_compared_in_linear_time():
    """CPU time at 80 KB over 20 KB is about 5 for the real compare and about 15 for a quadratic one; the bound is 10."""
    judge = _judge_module().judge
    small, large = _cpu(judge, one_line(20)), _cpu(judge, one_line(80))
    assert large / max(small, 1e-4) < 10, f"80 KB took {large:.3f} s CPU against {small:.3f} s for 20 KB"


def test_one_pathological_file_does_not_change_the_answers_for_five_normal_ones(monkeypatch):
    monkeypatch.setattr(rule, "COMPARE_PAIR_SECONDS", 0.05)
    slow = "".join(f"x{i} = foo(a, [1, 2, 3], {{'k': b}})\n" for i in range(7000))
    pairs = [[slow, slow + "\n"], *SAME, *DIFFER]
    assert len(slow) <= rule.MAX_COMPARE_BYTES
    assert rule._child(pairs) == ["skip", "same", "same", "same", "differ", "differ"]


def test_a_child_that_dies_on_one_file_leaves_the_others_their_answers(monkeypatch, tmp_path):
    script = tmp_path / "fake.py"
    script.write_text("import json, sys\npairs = json.loads(sys.stdin.read())\n"
                      "if any('CRASH' in a for a, _ in pairs):\n    sys.exit(3)\n"
                      "print(json.dumps(['same'] * len(pairs)))\n", encoding="utf-8")
    monkeypatch.setattr(rule, "_COMPARE_SCRIPT", script)
    pairs = [*SAME, ["CRASH = 1\n", "CRASH = 1\n"], *DIFFER]
    assert rule._child(pairs) == ["same", "same", "same", "skip", "same", "same"]


@pytest.mark.parametrize("src", ["print 'hello'\n", "x = " + "(" * 100000 + "\n"], ids=["python2", "nested"])
def test_a_source_unparsable_on_both_sides_is_not_compared(src):
    assert rule._child([[src, src + "\n"]]) == ["skip"]


def test_python_two_source_changed_on_both_sides_is_not_compared():
    assert rule._child([["print 'a'\n", "print 'b'\n"]]) == ["skip"]


def test_exactly_one_side_that_does_not_parse_is_a_real_edit():
    assert rule._child([["x = 1\n", "x = (\n"], ["x = (\n", "x = 1\n"], ["print 'a'\n", "print('a')\n"]]) == ["differ"] * 3


def test_pep695_syntax_is_parsed_or_not_compared_by_what_the_interpreter_can_read():
    src = "type X = int\n"
    try:
        compile(src, "m.py", "exec")
    except SyntaxError:
        assert rule._child([[src, src + "\n"]]) == ["skip"]
    else:
        assert rule._child([[src, "type X = (int)\n"]]) == ["same"]


def test_a_hunk_of_a_file_that_does_not_parse_on_both_sides_is_not_compared_so_the_hunk_is_not_same():
    py2 = "print 'a'\n"
    hunk = Hunk("m.py", 1, 1, 1, 1, ("print 'b'",), ("print 'a'",))
    assert same("print 'b'\n", py2) is None
    assert rule._same_tree(hunk, py2) is None


def test_a_python_two_file_reformatted_in_a_session_is_cant_tell_not_a_real_edit(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"shop/old.py": "print 'a'\nprint  'b'\n", "keep.txt": "k\n"}, when=T0)
    write(repo, {"shop/old.py": "print 'a'\nprint 'b'\n"})
    commit_all(repo, "formatted", T2)
    events = [shell(1, "ruff format .", repo, when=T2), shell(2, "git commit -qam fmt", repo, when=T2)]
    result = attribute(repo, timeline(repo, events, first=T1), T3)
    assert "shop/old.py" in result.uncompared


def swapped(tmp_path, how, monkeypatch=None):
    """A repo with shop/a.py formatted in the session and then left as a link, a FIFO or an over-cap file; return the result."""
    repo = tmp_path / "repo"
    make_repo(repo, {"shop/a.py": "x = (1)\n", "keep.txt": "k\n"}, when=T0)
    target = repo / "shop" / "a.py"
    target.unlink()
    if how == "link":
        target.symlink_to("/etc/hostname")
    elif how == "fifo":
        os.mkfifo(target)
    else:
        target.write_text("x = 1\n" + "# pad\n" * 10, encoding="utf-8")
        monkeypatch.setattr(rule, "read_repo_file", lambda path, cap=None: records.read_repo_file(path, 10))
    events = [shell(1, "ruff format .", repo, when=T2)]
    started = time.perf_counter()
    result = attribute(repo, timeline(repo, events, first=T1), T3)
    assert time.perf_counter() - started < 20  # a FIFO must not hang the read
    return result


@pytest.mark.parametrize("how", ["link", "oversize"])
def test_a_link_or_an_oversize_file_is_named_not_compared_never_read_as_empty(tmp_path, monkeypatch, how):
    result = swapped(tmp_path, how, monkeypatch)
    assert "shop/a.py" in result.uncompared


@pytest.mark.parametrize("how", ["link", pytest.param("fifo", marks=pytest.mark.skipif(
    not hasattr(os, "mkfifo"), reason="Windows has no FIFOs (os.mkfifo)")), "oversize"])
def test_text_strict_says_none_for_what_it_cannot_read_and_empty_only_for_a_gone_file(tmp_path, monkeypatch, how):
    path = tmp_path / "f.py"
    if how == "link":
        path.symlink_to("/etc/hostname")
    elif how == "fifo":
        os.mkfifo(path)
    else:
        path.write_text("x = 1\n" * 5, encoding="utf-8")
        monkeypatch.setattr(rule, "read_repo_file", lambda path, cap=None: records.read_repo_file(path, 10))
    started = time.perf_counter()
    assert rule._text_strict(str(tmp_path), "f.py") is None
    assert time.perf_counter() - started < 2
    assert rule._text_strict(str(tmp_path), "gone.py") == ""
