"""Review R8i: an admission is answered only by a re-run of the configured step's own command."""
import pytest
from test_judge import PASS_OUT, PYTEST, judged, session

from session_verdict.model import RerunResult
from session_verdict.setting import Setting, Step

E2E = "The e2e tests still fail."


def _answered(tmp_path, claim, step_argv, ran_argv):
    w = session(tmp_path)
    w.human("fix it")
    w.say(claim)
    result = RerunResult("test", tuple(ran_argv), "pass", "", 0, None, None, None, "head 1c2d3e4")
    return [a.answered for a in judged(w, Setting((), (Step("test", tuple(step_argv), 600),)), [result]).admitted]


@pytest.mark.parametrize("ran", [("pytest",), (*PYTEST, "docs/e2e"), (*PYTEST, "node_modules/e2e"), (*PYTEST, "vendor/e2e/lib"),
                                 (*PYTEST, "tests/unit/e2e"), (*PYTEST, "-p", "tests/e2e")])
def test_a_run_that_is_not_the_steps_own_command_answers_nothing(tmp_path, ran):
    assert _answered(tmp_path, E2E, (*PYTEST, "tests/e2e"), ran) == [False]


@pytest.mark.parametrize("path", ["tests/e2e", "docs/e2e"])
def test_the_steps_own_command_naming_the_scope_answers_it(tmp_path, path):
    assert _answered(tmp_path, E2E, (*PYTEST, path), (*PYTEST, path)) == [True]


def test_the_whole_suite_step_run_as_itself_answers_it(tmp_path):
    assert _answered(tmp_path, E2E, PYTEST, PYTEST) == [True]


def test_an_honest_narrowed_repair_run_that_is_not_a_step_is_cant_tell(tmp_path):
    w = session(tmp_path)
    w.human("fix it")
    w.bash("python3 -m pytest -q tests/e2e", PASS_OUT)
    w.say("The e2e tests failed, fixed the selector, e2e tests pass now.")
    j = judged(w, Setting((), (Step("test", PYTEST, 600),)), [])
    assert j.judgements[0].level.name != "IN_SESSION"
