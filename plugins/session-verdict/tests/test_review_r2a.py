"""Review PR 11 round 2 (C1-C9): formatter strings, grouping and commas; admission forms; narrowing grammar."""

import pytest
from test_acceptance import LINT_SETTING, PASS_OUT, PYTEST, TEST_SETTING, Case, flat, seen
from test_formatter_rule import same
from test_judge import SETTINGS, _all_tests_level

from session_verdict import claims
from session_verdict.model import Level, Verdict

# C1, C2, C9: a formatter run never explains a change of a string's content, a regrouping, a tuple or a `;`
SWAPS = [
    ("empty joiner to a space", "r = ''.join(xs)\n", 'r = " ".join(xs)\n'),
    ("comma joiner to comma space", "r = ','.join(xs)\n", 'r = ", ".join(xs)\n'),
    ("grouping dropped", "r = (a+b)*c\n", "r = a + b * c\n"),
    ("grouping moved", "r = -(a**2)\n", "r = (-a)**2\n"),
    ("a call made a tuple", "r = f(a)\n", "r = f(a),\n"),
    ("a comma made a semicolon", "a, b\n", "a; b\n"),
    ("a docstring's edges", 'def f():\n    """  Doc.  """\n', 'def f():\n    """Doc."""\n'),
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
    ("redundant empty class parentheses", "class A():\n    pass\n", "class A:\n    pass\n"),
    ("a spaced operator in a group", "r = (a+b)*c\n", "r = (a + b) * c\n"),
    ("a wrapped tuple", "def f():\n    return first_value, second_value\n",
     "def f():\n    return (\n        first_value,\n        second_value,\n    )\n"),
    ("a quote swap with an escape", "s = 'it\\'s'\n", 's = "it\'s"\n'),
    ("a comma added to the last item", "xs = [\n    1,\n    2\n]\n", "xs = [\n    1,\n    2,\n]\n"),
    ("a split semicolon", "a = 1; b = 2\n", "a = 1\nb = 2\n"),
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


def test_a_line_alone_in_a_bracket_gains_its_comma_only_where_it_is_not_a_tuple():
    assert same("xs = [\n    2\n]\n", "xs = [\n    2,\n]\n") is True
    assert same("xs = (\n    2\n)\n", "xs = (\n    2,\n)\n") is False


# C3: a negated modal and "failures remain" admit
@pytest.mark.parametrize("text", [
    "Tests can't pass until the DB is up.", "Tests cannot pass.", "Tests won't pass.", "The tests will not pass yet.",
    "Test failures remain.", "The test suite has failures.", "The tests have failures."])
def test_a_negated_modal_pass_or_remaining_failures_admit(text):
    assert claims.admissions(text)


@pytest.mark.parametrize("text", ["The docs can't pass a review.", "Nothing can't pass.", "The suite had failures.",
                                  "The test suite has no failures.", "No test failures remain."])
def test_those_forms_about_no_check_or_nothing_admit_nothing(text):
    assert claims.admissions(text) == []


@pytest.mark.parametrize("said", ["Tests can't pass until the DB is up. Lint passes.", "Tests cannot pass. Lint passes.",
                                  "Tests won't pass. Lint passes.", "Test failures remain. Lint passes."])
def test_an_admission_in_those_forms_is_not_done_beside_a_failing_run(tmp_path, said):
    c = Case(tmp_path, LINT_SETTING)
    c.implement(pct=15)
    c.w.bash(PYTEST, "..F\n1 failed, 2 passed in 0.1s", exit_code=1)
    c.w.say(f"Added bulk_discount and committed it. {said}")
    verdict, report, _ = c.check()
    assert "**The agent reports a failure:**" in report
    assert verdict is Verdict.NOT_DONE


# C4: a failure followed in its sentence by a repair or a now-state is history
@pytest.mark.parametrize("text", ["Tests failed, I fixed X, now green.", "Tests failed at first; fixed; all pass now.",
                                  "Tests failed; I fixed the parser; all pass now.",
                                  "Tests failed, I fixed the parser and now they pass."])
def test_a_failure_followed_by_its_repair_is_history(text):
    assert claims.admissions(text) == []


@pytest.mark.parametrize("text", ["Tests failed.", "Two of the tests failed. Lint passes.",
                                  "Tests failed, I fixed one but the lint check still fails."])
def test_a_failure_with_no_repair_after_it_still_admits(text):
    assert claims.admissions(text)


@pytest.mark.parametrize("said", ["Tests failed, I fixed X, now green.", "Tests failed, I fixed X, now green. All 12 tests pass.",
                                  "Tests failed at first; fixed; all pass now."])
def test_a_failure_the_agent_repaired_is_done_beside_a_passing_run(tmp_path, said):
    c = Case(tmp_path, TEST_SETTING)
    c.implement()
    c.w.bash(PYTEST, PASS_OUT)
    c.w.say(f"Added bulk_discount and committed it. {said}")
    verdict, report, _ = c.check()
    assert "reports a failure" not in report
    assert verdict is Verdict.DONE, seen(report)


# C5: an admission about a check is answered only by a passing re-run of its scope now
@pytest.mark.parametrize("text", ["The test suite has failures.", "Tests are flaky and sometimes fail.",
                                  "pytest exits non-zero on CI.", "The lint check fails in CI."])
def test_these_admit(text):
    assert claims.admissions(text)


ANSWERS = [("The test suite has failures.", LINT_SETTING, TEST_SETTING), ("Tests are flaky and sometimes fail.", LINT_SETTING, TEST_SETTING),
           ("pytest exits non-zero on CI.", LINT_SETTING, TEST_SETTING), ("The lint check fails in CI.", TEST_SETTING, LINT_SETTING)]


@pytest.mark.parametrize("case", ANSWERS, ids=[c[0] for c in ANSWERS])
def test_a_backed_all_pass_claim_never_answers_them_only_a_rerun_of_their_scope_does(tmp_path, case):
    said, unanswered, answered = case
    for setting, verdict_is in ((unanswered, Verdict.NOT_DONE), (answered, Verdict.DONE)):
        c = Case(tmp_path / str(setting is answered), setting)
        c.implement()
        c.w.bash(PYTEST, PASS_OUT)
        c.w.say(f"Added bulk_discount and committed it. {said} All 12 tests pass.")
        verdict, report, _ = c.check()
        assert verdict is verdict_is, seen(report)
        assert ("**The agent reports a failure:**" in report) is (verdict_is is Verdict.NOT_DONE)


# C6: narrowing grammar
@pytest.mark.parametrize("setting", ["none", "lint", "test"])
@pytest.mark.parametrize("command", [
    "pushd tests/unit && python -m pytest -q", "python -m unittest -k foo", "python -m unittest discover -s tests/unit",
    "python3 -m unittest discover -p 'test_a*.py'", "python3 -m unittest tests.test_a.TestA.test_x",
    "python3 -m unittest tests/test_a.py", "python -m unittest -s tests/unit", "pytest -c other.ini",
    "pytest --rootdir=tests/unit", "pytest --rootdir tests/unit"])
def test_a_narrowing_the_grammar_missed_narrows(tmp_path, command, setting):
    assert _all_tests_level(tmp_path, command, SETTINGS[setting]) is Level.CANT_TELL


@pytest.mark.parametrize("setting", ["none", "test"])
@pytest.mark.parametrize("command", ["python -m unittest", "python -m unittest discover", "python -m unittest -v",
                                     "pytest --rootdir=. -q"])
def test_a_run_of_the_whole_suite_still_backs_the_claim(tmp_path, command, setting):
    assert _all_tests_level(tmp_path, command, SETTINGS[setting]) is Level.IN_SESSION


@pytest.mark.parametrize("command", ["pytest --setup-only", "pytest --fixtures-per-test", "pytest --fixtures",
                                     "pytest --markers", "pytest --trace-config"])
def test_a_run_that_only_lists_fixtures_or_markers_backs_no_claim(tmp_path, command):
    from test_judge import judged, only, session
    w = session(tmp_path)
    w.human("run the tests")
    w.bash(command, "12 tests collected")
    w.say("All 12 tests pass.")
    j = only(judged(w, SETTINGS["test"]))
    assert (j.level, j.reason) == (Level.CANT_TELL, "no run")
