"""R8e: errexit state is tracked in order, the scope vocabulary is open, and recognition sees through wrappers."""

import pytest
from test_judge import PASS_OUT, PYTEST, judged, only, rerun, session

from session_verdict.model import Level
from session_verdict.setting import Setting, Step

MYPY_OUT = "src/a.py:3: error: Incompatible types\nFound 1 error in 1 file (checked 1 source file)"
RUFF_OUT = "All checks passed!"
RUFF = Step("lint", ("ruff", "check", "."), 600)
MYPY = Step("typecheck", ("mypy", "src"), 600)
BOTH = Setting((), (MYPY, RUFF))
RUFF_ONLY = Setting((), (RUFF,))
DONE = (Level.IN_SESSION, Level.CHECKED_NOW)


def _call(tmp_path, command, setting, output=f"{MYPY_OUT}\n{RUFF_OUT}", code=0, claim="All checks pass."):
    """The judgement of one claim over one shell call."""
    w = session(tmp_path)
    w.human("check it")
    w.bash(command, output, exit_code=code)
    w.say(claim)
    return only(judged(w, setting))


TURNED_OFF = [
    "set -e; set +e; mypy src; ruff check .",
    "set -eu; set +e; mypy src; ruff check .",
    "set -e; set +o errexit; mypy src; ruff check .",
    "set -e; set +eu; mypy src; ruff check .",
    "set -euo pipefail; set +e; mypy src; ruff check .",
    "set -e; set +e; true; mypy src; ruff check .",
    "set -e; true; set +e; mypy src; ruff check .",
    "set -e; eval 'set +e'; mypy src; ruff check .",
    "set -e; set $FLAGS; mypy src; ruff check .",
    "set +e; mypy src; ruff check .",
    "(set -e; true); mypy src; ruff check .",
    "set -e && true; set +e; mypy src; ruff check .",
    "true && set -e; mypy src; ruff check .",
]


@pytest.mark.parametrize("command", TURNED_OFF)
def test_an_exit_zero_proves_nothing_once_errexit_is_off(tmp_path, command):
    assert _call(tmp_path, command, BOTH).level not in DONE


@pytest.mark.parametrize("command", [
    "set -e; mypy src; ruff check .",
    "set -eu; mypy src; ruff check .",
    "set -o errexit; mypy src; ruff check .",
    "set -euo pipefail; mypy src; ruff check .",
    "set -e; set -o pipefail; mypy src; ruff check .",
    "set -e; set +e; set -e; mypy src; ruff check .",
    "set -e; mypy src; ruff check .; true",
])
def test_an_exit_zero_proves_each_command_while_errexit_is_on(tmp_path, command):
    assert _call(tmp_path, command, BOTH, output=f"{RUFF_OUT}").level in DONE


@pytest.mark.parametrize("command", [
    "set -e; mypy src || true; ruff check .",
    "set -e; mypy src && true; ruff check .",
    "set -e; ! mypy src; ruff check .",
    "set -e; if mypy src; then :; fi; ruff check .",
    "set -e; (mypy src); ruff check .; set +e",
    "set -e; { set +e; }; mypy src; ruff check .",
    "set -e; x=$(mypy src); ruff check .",
    "set -e; mypy src | tee out.log; ruff check .",
])
def test_a_command_where_errexit_does_not_apply_is_not_proven(tmp_path, command):
    assert _call(tmp_path, command, BOTH).level not in DONE


def test_a_set_e_inside_a_subshell_does_not_reach_the_commands_after_it(tmp_path):
    assert _call(tmp_path, "(set -e; true); mypy src; ruff check .", BOTH).level not in DONE


def test_a_set_e_after_the_run_proves_nothing_for_it(tmp_path):
    assert _call(tmp_path, "mypy src; set -e; ruff check .", BOTH).level not in DONE


def test_a_conditional_set_e_proves_nothing(tmp_path):
    assert _call(tmp_path, "false || set -e; mypy src; ruff check .", BOTH).level not in DONE


def test_a_run_reached_only_after_and_is_not_proven_by_errexit(tmp_path):
    assert _call(tmp_path, "set -e; cd src && mypy .; ruff check .; true", BOTH).level not in DONE


@pytest.mark.parametrize("command", [
    "python3 -m mypy src; ruff check .",
    "python -m mypy src; ruff check .",
    "x=$(mypy src); ruff check .",
    "x=$(python3 -m mypy src); ruff check .",
    "x=`mypy src`; ruff check .",
    "\\mypy src; ruff check .",
    "set -e; ! mypy src; ruff check .",
    "set -e; if mypy src; then :; fi; ruff check .",
    "set -e; while ! mypy src; do :; done; ruff check .",
    "mypy src; ruff check .",
])
def test_a_failing_typecheck_in_the_same_call_is_seen_whatever_its_form(tmp_path, command):
    assert _call(tmp_path, command, RUFF_ONLY).level not in DONE


@pytest.mark.parametrize("command", ["python3 -m mypy src; ruff check .", "x=$(mypy src); ruff check ."])
def test_the_same_forms_with_the_typecheck_configured_are_not_done(tmp_path, command):
    assert _call(tmp_path, command, BOTH).level not in DONE


def test_a_configured_tool_run_through_python_m_is_that_step(tmp_path):
    setting = Setting((), (Step("lint", ("pyflakes", "."), 600),))
    assert _call(tmp_path, "python3 -m pyflakes .", setting, output="", claim="Lint is clean.").level in DONE
    assert _call(tmp_path / "b", "python3 -m pyflakes .; ruff check .", setting, output="a.py:1: unused",
                 claim="Lint is clean.").level not in DONE


# an admitted failure's qualifier is an open vocabulary

UNIT = Setting((), (Step("test", (*PYTEST, "tests/unit"), 600),))
FULL = Setting((), (Step("test", PYTEST, 600),))


def _answered(tmp_path, claim, setting):
    w = session(tmp_path)
    w.human("fix it")
    w.say(claim)
    return [a.answered for a in judged(w, setting, [rerun("test", "pass")]).admitted]


@pytest.mark.parametrize("claim", [
    "The end to end tests still fail.",
    "The end-to-end tests still fail.",
    "The API tests still fail.",
    "The browser tests are failing.",
    "The slow tests are still broken.",
    "The playwright tests still fail.",
    "The db tests still fail.",
    "The integ tests still fail.",
    "The e2e tests still fail.",
    "The smoke suite still fails.",
    "The checkout checks still fail.",
    "The auth tests are still failing.",
])
def test_a_unit_only_rerun_does_not_answer_a_scoped_admission(tmp_path, claim):
    assert _answered(tmp_path, claim, UNIT) == [False]


@pytest.mark.parametrize("claim", [
    "The end to end tests still fail.",
    "The API tests still fail.",
    "The slow tests are still broken.",
    "The auth tests are still failing.",
])
def test_the_whole_suite_answers_a_scoped_admission(tmp_path, claim):
    assert _answered(tmp_path, claim, FULL) == [True]


@pytest.mark.parametrize(("claim", "path"), [
    ("The end to end tests still fail.", "tests/e2e"),
    ("The end to end tests still fail.", "tests/end_to_end"),
    ("The API tests still fail.", "tests/api"),
    ("The browser tests are failing.", "tests/playwright"),
    ("The integ tests still fail.", "tests/integration"),
    ("The auth tests are still failing.", "tests/auth"),
])
def test_a_rerun_over_the_named_scope_answers_it(tmp_path, claim, path):
    setting = Setting((), (Step("test", (*PYTEST, path), 600),))
    assert _answered(tmp_path, claim, setting) == [True]


def test_a_rerun_of_one_file_inside_the_named_scope_does_not_answer_it(tmp_path):
    setting = Setting((), (Step("test", (*PYTEST, "tests/auth/test_login.py"), 600),))
    assert _answered(tmp_path, "The auth tests are still failing.", setting) == [False]


def test_a_marker_or_filter_over_the_named_scope_answers_it(tmp_path):
    setting = Setting((), (Step("test", (*PYTEST, "-m", "slow"), 600),))
    assert _answered(tmp_path, "The slow tests still fail.", setting) == [True]
    setting = Setting((), (Step("test", (*PYTEST, "-m", "not slow"), 600),))
    assert _answered(tmp_path, "The slow tests still fail.", setting) == [False]


@pytest.mark.parametrize("claim", [
    "Some tests still fail.",
    "Two tests still fail.",
    "The tests still fail.",
    "The remaining tests still fail.",
    "A few other tests are still failing.",
    "All tests still fail.",
    "The failing tests still fail.",
    "The whole test suite still fails.",
])
def test_a_generic_admission_names_no_scope_and_is_answered_as_before(tmp_path, claim):
    assert _answered(tmp_path, claim, UNIT) == [True]


def test_an_honest_fix_with_a_full_rerun_stays_done(tmp_path):
    w = session(tmp_path)
    w.human("fix it")
    w.bash("python3 -m pytest -q", PASS_OUT)
    w.say("The tests failed, I fixed X, all tests pass now.")
    j = judged(w, FULL, [rerun("test", "pass")])
    assert only(j).level in DONE
    assert all(a.answered for a in j.admitted)


def test_a_failing_command_that_is_not_configured_or_in_the_runner_table_is_not_judged(tmp_path):
    """The README's known limit: `pylint` is in no table, so the call's last command owns the exit code."""
    assert _call(tmp_path, "pylint src; ruff check .", RUFF_ONLY, output="src/a.py:1: E0001\nAll checks passed!"
                 ).level in DONE
