"""Review R8b: a formatter's change is formatter-only when both sides of a .py file parse to one AST (SV-3, SV-8, SV-9)."""
import subprocess
import time

import pytest
from gitfix import commit_all, make_repo, write
from test_attribution import FILES, T0, T1, T2, T3, edit, shell, timeline
from test_formatter_rule import same
from test_review_r9b_compare import _judge_module
from test_verdict import HEAD, run

from session_verdict import attribution as rule
from session_verdict.attribution import Attribution, attribute
from session_verdict.gitrepo import Hunk
from session_verdict.model import Verdict


def formatted(tmp_path, before, after, path="shop/pricing.py", command="ruff format ."):
    """A repo holding before at the session start, a formatter run that left after, committed by the agent."""
    repo = tmp_path / "repo"
    make_repo(repo, {path: before, "keep.txt": "k\n"}, when=T0)
    write(repo, {path: after})
    commit_all(repo, "formatted", T2)
    events = [shell(1, command, repo, when=T2), shell(2, "git commit -qam fmt", repo, when=T2)]
    return attribute(repo, timeline(repo, events, first=T1), T3)


SAME_AST = [
    ("a = (1, 2)\n", "a = 1, 2\n"),
    ("a = ((1, 2))\n", "a = (1, 2)\n"),
    ("f(a, b,)\n", "f(a, b)\n"),
    ("x = 'a'\n", 'x = "a"\n'),
    ("x = [1,\n  2]\n", "x = [\n    1,\n    2,\n]\n"),
    ("a = 1\nb = 2\n", "a = 1\n\n\nb = 2\n"),
    ("x = 0xff\n", "x = 0xFF\n"),
]

REAL_EDIT = [
    ("def f(x):\n    check(x)\n    return x\n", "def f(x):\n    # check(x)\n    return x\n"),
    ("d = {'admin': 1}\n", "d = {admin: 1}\n"),
    ("s = f'{admin}'\n", "s = f'{guest}'\n"),
    ("v = max(10, +2)\n", "v = max(10 + 2)\n"),
    ("x = 0x10\n", "x = 17\n"),
    ("def f():\n    '''one'''\n", "def f():\n    '''two'''\n"),
    ("import b\nimport a\n", "import a\nimport b\n"),
    ("x = 1\n", "x = (\n"),
    ("a = 1\nb = 2\n", "a = 1  # note\nb = 2\n"),
    ("def f():\n    return 1\n", "def f():\n    # why\n    return 1\n"),
]


@pytest.mark.parametrize(("before", "after"), SAME_AST)
def test_a_py_rewrite_with_one_ast_is_formatter_only(tmp_path, before, after):
    a = formatted(tmp_path, before, after)
    assert a.unattributed == () and a.uncompared == ()


@pytest.mark.parametrize(("before", "after"), REAL_EDIT)
def test_a_py_rewrite_with_another_ast_or_one_that_does_not_parse_is_a_real_edit(tmp_path, before, after):
    a = formatted(tmp_path, before, after)
    assert {h.path for h in a.unattributed} == {"shop/pricing.py"} and a.uncompared == ()


def test_a_real_edit_beside_a_formatted_hunk_is_not_hidden(tmp_path):
    before = "a = (1, 2)\n" + "pad = 0\n" * 5 + "check(x)\n"
    after = "a = 1, 2\n" + "pad = 0\n" * 5 + "# check(x)\n"
    a = formatted(tmp_path, before, after)
    assert [h.added for h in a.unattributed] == [("# check(x)",)]


@pytest.mark.parametrize(("path", "before", "after", "command"), [
    ("web/a.ts", "run();\n", "/* run(); */\n", "prettier --write ."),
    ("web/a.json", '{"a": 1}\n', '{\n  "a": 2\n}\n', "prettier --write ."),
    ("web/a.js", "a = 1\n", "a = 1;\n", "eslint --fix ."),
    ("main.go", "package main\nfunc f() {}\n", "package main\n\nfunc f() {}\n", "gofmt -w ."),
])
def test_a_non_python_formatter_change_is_never_formatter_only(tmp_path, path, before, after, command):
    a = formatted(tmp_path, before, after, path=path, command=command)
    assert [h.path for h in a.unattributed] == [path] and a.uncompared == (path,)


def test_a_formatter_change_over_the_size_cap_is_not_compared(tmp_path, monkeypatch):
    monkeypatch.setattr(rule, "MAX_COMPARE_BYTES", 10)
    a = formatted(tmp_path, "a = 1\nb = (2)\nc = 3\n", "a = 1\n\nb = 2\nc = 3\n")
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"] and a.uncompared == ("shop/pricing.py",)


def test_the_size_cap_is_in_the_limits_file():
    assert rule.MAX_COMPARE_BYTES == rule._LIMITS["max_compare_bytes"] > 0


def test_a_hunk_no_formatter_could_have_written_is_not_called_uncompared(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"web/a.ts": "run();\n"}, when=T0)
    write(repo, {"web/a.ts": "/* run(); */\n"})
    a = attribute(repo, timeline(repo, []), T3)
    assert [h.path for h in a.unattributed] == ["web/a.ts"] and a.uncompared == ()


def test_sv8_an_unclosed_quote_with_backslashes_costs_no_time(tmp_path):
    before, after = "x = 'a" + "\\" * 33 + "'\n", "x = 'a" + "\\" * 33 + "\n"
    started = time.process_time()
    _judge_module().judge(before, after)  # in this process: CPU time, no interpreter spawn in the bound
    assert time.process_time() - started < 0.5
    a = formatted(tmp_path, before, after)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_sv9_a_long_rewrite_is_compared_by_ast_not_by_similarity(tmp_path):
    words = [f"w{(i * 7919) % 1000003}" for i in range(500)]
    before = "x = [" + ", ".join(repr(w) for w in words) + "]\n"
    turned = [w[::-1] if i % 2 == 0 else w for i, w in enumerate(words)]
    after = "x = [" + ", ".join(repr(w) for w in turned) + "]\n"
    started = time.process_time()
    _judge_module().judge(before, after)  # in this process: CPU time, no interpreter spawn in the bound
    assert time.process_time() - started < 0.5
    a = formatted(tmp_path, before, after)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_the_verdict_is_cant_tell_naming_the_uncompared_file():
    d = run(attribution=Attribution((), (), HEAD, (), ("web/a.ts",)))
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == "a formatter changed `web/a.ts` and the check could not compare it, so it may be more than formatting."
    assert any("web/a.ts" in line for line in d.could_not_see)


def test_the_agents_own_edit_then_a_formatter_is_formatter_only_when_the_edits_replay_to_the_same_tree(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, FILES, when=T0)
    write(repo, {"shop/pricing.py": "a = 1\nb = [1, 2]\n"})
    commit_all(repo, "formatted", T2)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = [1,2]", when=T1),
              shell(2, "ruff format .", repo, when=T2), shell(3, "git commit -qam fmt", repo, when=T2)]
    assert attribute(repo, timeline(repo, events, first=T1), T3).unattributed == ()


def test_an_edit_then_a_formatter_that_also_changed_a_value_is_not_explained(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, FILES, when=T0)
    write(repo, {"shop/pricing.py": "a = 1\nb = [1, 3]\n"})
    commit_all(repo, "formatted", T2)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = [1,2]", when=T1),
              shell(2, "ruff format .", repo, when=T2), shell(3, "git commit -qam fmt", repo, when=T2)]
    assert {h.path for h in attribute(repo, timeline(repo, events, first=T1), T3).unattributed} == {"shop/pricing.py"}


@pytest.mark.parametrize("failure", [OSError("no exec"), subprocess.TimeoutExpired("x", 1)])
def test_a_compare_that_cannot_be_run_or_answers_late_is_not_compared(monkeypatch, failure):
    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(rule.subprocess, "run", fail)
    assert same("x = (1)\n", "x = 1\n") is None


@pytest.mark.parametrize("done", [subprocess.CompletedProcess([], -11, "", ""), subprocess.CompletedProcess([], 0, "", ""),
                                  subprocess.CompletedProcess([], 1, "same", "")])
def test_a_compare_child_that_crashed_or_said_nothing_is_not_compared(monkeypatch, done):
    monkeypatch.setattr(rule.subprocess, "run", lambda *args, **kwargs: done)
    assert same("x = (1)\n", "x = 1\n") is None


def test_a_run_that_has_spent_the_total_budget_compares_nothing_more(monkeypatch):
    monkeypatch.setattr(rule, "MAX_COMPARE_TOTAL_BYTES", 20)
    assert same("x = (1)\n", "x = 1\n") is True
    compare = rule._Compare(spent=20)
    hunk = Hunk("m.py", 1, 1, 1, 1, ("x = (1)",), ("x = 1",))
    assert rule._same_tree(hunk, "x = 1\n", compare) is None


def test_a_source_nested_deeper_than_the_parser_holds_is_not_compared_and_never_stops_this_process():
    deep = "x = " + "a + " * 60000 + "1\n"
    hunk = Hunk("m.py", 1, 1, 1, 1, ("x = 1",), (deep.rstrip("\n"),))
    assert len(deep) <= rule.MAX_COMPARE_BYTES
    assert rule._same_tree(hunk, deep) is None


def test_a_source_at_the_size_cap_is_compared_within_the_time_the_limits_file_allows():
    line = "x = foo(a, [1, 2, 3], {'k': b})\n"
    text = line * (rule.MAX_COMPARE_BYTES // len(line))
    rows = tuple(text.rstrip("\n").split("\n"))
    started = time.perf_counter()
    assert rule._same_tree(Hunk("m.py", 1, 0, 1, len(rows), (), rows), text) is False
    assert time.perf_counter() - started < rule.COMPARE_SECONDS
