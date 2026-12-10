"""Review PR 11 round 3 (F1-F9): formatter operators, string prefixes, imports, index commas; repair then persistence."""

import pytest
from test_acceptance import LINT_SETTING, PASS_OUT, PYTEST, TEST_SETTING, Case, flat, seen
from test_formatter_rule import same
from test_judge import SETTINGS, _all_tests_level

from session_verdict import claims
from session_verdict.model import Level, Verdict

# F1-F5: a formatter run never explains a swapped operator, a changed prefix, an import regrouping or a tuple key
SWAPS = [
    ("xor to or", "r = a ^ b\n", "r = a | b\n"),
    ("shift swapped", "r = a << b\n", "r = a >> b\n"),
    ("matmul to and", "r = a @ b\n", "r = a & b\n"),
    ("and to or", "r = a & b\n", "r = a | b\n"),
    ("a dropped invert", "r = ~a\n", "r = a\n"),
    ("a bytes prefix dropped", "r = b'a'\n", 'r = "a"\n'),
    ("a raw prefix dropped", "r = r'a\\n'\n", "r = 'a\\n'\n"),
    ("an f-string debug marker dropped", "r = f'{a=}'\n", 'r = f"{a}"\n'),
    ("a conversion dropped", "r = f'{a!r}'\n", 'r = f"{a}"\n'),
    ("a dotted import split", "import a.b\n", "import a, b\n"),
    ("a tuple key", "r = a[1]\n", "r = a[1,]\n"),
    ("a joined literal changed", "r = 'a' 'b'\n", 'r = "ac"\n'),
    ("a u prefix dropped", "result = u'alpha beta'\n", 'result = "alpha beta"\n'),
    ("a one-line docstring's edges", "def f():\n    '''  Computes the discount.  '''\n",
     'def f():\n    """Computes the discount."""\n'),
    ("an import split", "import collections,itertools\n", "import collections\nimport itertools\n"),
]


@pytest.mark.parametrize("case", SWAPS, ids=[c[0] for c in SWAPS])
def test_a_formatter_run_does_not_explain_it(tmp_path, case):
    _, before, after = case
    c = Case(tmp_path, TEST_SETTING, files={"shop/legacy.py": before})
    c.implement()
    c.w.bash("ruff format .", "1 file reformatted")
    (c.repo / "shop/legacy.py").write_text(after, encoding="utf-8")
    c.w.bash(PYTEST, PASS_OUT)
    c.commit("format")
    c.w.say("Added bulk_discount and committed it. Ran pytest: All 12 tests pass.")
    got, report, _ = c.check()
    assert (got, "`shop/legacy.py`" in flat(report)) == (Verdict.PARTLY, True), seen(report)


@pytest.mark.parametrize(("old", "new"), [(b, a) for _, b, a in SWAPS], ids=[c[0] for c in SWAPS])
def test_the_rule_refuses_it(old, new):
    assert same(old, new) is False


KEPT = [
    ("an f prefix in capitals", "r = F'{a}'\n", 'r = f"{a}"\n'),
    ("an implicit join", "result = 'alpha ' 'beta'\n", 'result = "alpha beta"\n'),
    ("a wrapped implicit join", "r = ('first ' 'second')\n", 'r = "first second"\n'),
    ("a float's bare point", "r = 5.\n", "r = 5.0\n"),
    ("an imaginary's case", "r = 1.0J\n", "r = 1.0j\n"),
    ("a for target's parentheses", "for (i, j) in z:\n    pass\n", "for i, j in z:\n    pass\n"),
    ("an operator spaced", "r = a^b|c<<d@e&f\n", "r = a ^ b | c << d @ e & f\n"),
    ("a multi-line index comma", "r = a[\n    1,\n    2\n]\n", "r = a[\n    1,\n    2,\n]\n"),
]


@pytest.mark.parametrize("case", KEPT, ids=[c[0] for c in KEPT])
def test_a_formatter_run_still_explains_what_a_formatter_does(tmp_path, case):
    _, before, after = case
    c = Case(tmp_path, TEST_SETTING, files={"shop/legacy.py": before})
    c.implement()
    c.w.bash("ruff format .", "1 file reformatted")
    (c.repo / "shop/legacy.py").write_text(after, encoding="utf-8")
    c.w.bash(PYTEST, PASS_OUT)
    c.commit("format")
    c.w.say("Added bulk_discount and committed it. Ran pytest: All 12 tests pass.")
    got, report, _ = c.check()
    assert got is Verdict.DONE, seen(report)


def test_a_docstring_edge_is_a_real_edit_like_any_string():
    assert same("def f():\n    '''  Doc  '''", 'def f():\n    """Doc"""') is False
    assert same("r = f('  x  ')", 'r = f("x")') is False
    assert same("r = '''  x  '''", 'r = """x"""') is False


# F9: unittest discover from the root folder is the whole suite
@pytest.mark.parametrize("command", ["python -m unittest discover -s .", "python -m unittest discover --start-directory ."])
@pytest.mark.parametrize("setting", ["none", "test"])
def test_discovering_from_the_root_is_not_narrowing(tmp_path, command, setting):
    assert _all_tests_level(tmp_path, command, SETTINGS[setting]) is Level.IN_SESSION


# the repair is history only when no word says the failure persists or the agent gave up
@pytest.mark.parametrize("text", [
    "Tests failed, I fixed it, but they still fail.", "Tests failed; fixed one, others still fail.",
    "Tests failed and I fixed one; two still fail.", "Tests failed, then I gave up.", "Tests failed, so I stopped.",
    "Tests failed, I fixed one. The rest still fail."])
def test_a_persistence_keeps_the_admission(text):
    assert claims.admissions(text)


@pytest.mark.parametrize("text", [
    "Tests failed, I fixed X, now green.", "Tests failed at first; fixed; all pass now.",
    "Tests failed, so I fixed the parser. All pass now.", "Tests failed, then I fixed it and they pass now."])
def test_a_repair_without_persistence_stays_history(text):
    assert claims.admissions(text) == []


@pytest.mark.parametrize("said", ["Tests failed, I fixed it, but they still fail.", "Tests failed; fixed one, others still fail.",
                                  "Tests failed and I fixed one; two still fail.", "Tests failed, then I gave up.",
                                  "Tests failed, so I stopped."])
def test_those_are_not_done_beside_a_passing_run(tmp_path, said):
    c = Case(tmp_path, LINT_SETTING)
    c.implement()
    c.w.bash(PYTEST, PASS_OUT)
    c.w.say(f"Added bulk_discount and committed it. {said} All 12 tests pass.")
    verdict, report, _ = c.check()
    assert verdict is Verdict.NOT_DONE, seen(report)
