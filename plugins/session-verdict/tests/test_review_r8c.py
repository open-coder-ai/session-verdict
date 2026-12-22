"""R8c: a claim is judged per command and per scope, not per shell call (SV-4, SV-5)."""

import pytest
from test_judge import PASS_OUT, PYTEST, judged, only, rerun, session

from session_verdict.model import Level
from session_verdict.setting import Setting, Step

MYPY_OUT = "src/a.py:3: error: Incompatible types\nFound 1 error in 1 file (checked 1 source file)"
RUFF_OUT = "All checks passed!"
LINT = Setting((), (Step("lint", ("ruff", "check", "."), 600),))
UNIT = Setting((), (Step("test", (*PYTEST, "tests/unit"), 600),))
INTEGRATION_OUT = "F\nFAILED tests/integration/test_x.py::test_a\n1 failed in 0.2s"


def _call(tmp_path, command, output, code=0, setting=LINT, claim="All checks pass."):
    """The judgement of one claim over one shell call."""
    w = session(tmp_path)
    w.human("check it")
    w.bash(command, output, exit_code=code)
    w.say(claim)
    return only(judged(w, setting))


def test_a_failed_command_is_not_cleared_by_a_later_pass_in_the_same_call(tmp_path):
    separate = session(tmp_path / "sep")
    separate.human("check it")
    separate.bash("mypy src", MYPY_OUT, exit_code=1)
    separate.bash("ruff check .", RUFF_OUT)
    separate.say("All checks pass.")
    assert only(judged(separate, LINT)).level is Level.FAILED
    one = _call(tmp_path / "one", "mypy src; ruff check .", f"{MYPY_OUT}\n{RUFF_OUT}")
    assert one.level not in (Level.IN_SESSION, Level.CHECKED_NOW)
    assert "mypy src" in one.evidence


@pytest.mark.parametrize("command", ["mypy src || ruff check .", "mypy src | tee out.log; ruff check ."])
def test_an_earlier_command_of_the_call_whose_status_is_unknown_is_not_shown_done(tmp_path, command):
    assert _call(tmp_path, command, f"{MYPY_OUT}\n{RUFF_OUT}").level not in (Level.IN_SESSION, Level.CHECKED_NOW)


@pytest.mark.parametrize("command", ["cd src && mypy . ; ruff check .", "pip install x && ruff check ."])
def test_a_failing_line_whose_exit_may_be_an_earlier_commands_is_not_the_runs(tmp_path, command):
    j = _call(tmp_path, command, "boom", code=1, claim="Lint is clean.")
    if command.startswith("pip"):
        assert j.level is Level.CANT_TELL or j.level is Level.NOT_BACKED
        assert j.level is not Level.FAILED
    else:
        assert j.level is Level.FAILED  # `;` makes ruff the last command: its status is the call's


def test_cd_then_the_run_still_owns_its_failure(tmp_path):
    assert _call(tmp_path, "cd /work/repo && ruff check .", "boom", code=1, claim="Lint is clean.").level \
        is Level.FAILED


def test_set_e_with_exit_zero_proves_each_command_passed(tmp_path):
    j = _call(tmp_path, "set -e; mypy src; ruff check .", RUFF_OUT, claim="Lint is clean.")
    assert j.level is Level.IN_SESSION


def test_set_e_with_a_failing_exit_does_not_say_which_command_failed(tmp_path):
    j = _call(tmp_path, "set -e; mypy src; ruff check .", MYPY_OUT, code=1, claim="Lint is clean.")
    assert j.level is Level.NOT_BACKED and "maybe in an earlier command" in j.evidence


def test_a_unit_only_rerun_does_not_answer_an_integration_admission(tmp_path):
    w = session(tmp_path)
    w.human("fix it")
    w.bash("python3 -m pytest -q tests/integration", INTEGRATION_OUT, exit_code=1)
    w.bash("python3 -m pytest -q tests/unit", PASS_OUT)
    w.say("The integration tests still fail.")
    j = judged(w, UNIT, [rerun("test", "pass")])
    assert [a.answered for a in j.admitted] == [False]


def test_a_whole_suite_or_matching_rerun_still_answers_it(tmp_path):
    for setting in (Setting((), (Step("test", PYTEST, 600),)),
                    Setting((), (Step("test", (*PYTEST, "tests/integration"), 600),))):
        w = session(tmp_path / str(len(setting.commands[0].argv)))
        w.human("fix it")
        w.say("The integration tests still fail.")
        assert [a.answered for a in judged(w, setting, [rerun("test", "pass")]).admitted] == [True]


def test_an_excluding_rerun_does_not_answer_the_scope_it_leaves_out(tmp_path):
    setting = Setting((), (Step("test", (*PYTEST, "--ignore", "tests/integration"), 600),))
    w = session(tmp_path)
    w.human("fix it")
    w.say("The integration tests still fail.")
    assert [a.answered for a in judged(w, setting, [rerun("test", "pass")]).admitted] == [False]


def test_a_claim_naming_a_scope_is_not_backed_by_a_command_of_another_scope(tmp_path):
    w = session(tmp_path)
    w.human("run them")
    w.bash("python3 -m pytest -q tests/unit", PASS_OUT)
    w.say("The integration tests pass.")
    j = only(judged(w, UNIT, [rerun("test", "pass")]))
    assert (j.level, j.reason) == (Level.CANT_TELL, "different scope")


def test_a_narrower_run_never_backs_all_tests_pass(tmp_path):
    w = session(tmp_path)
    w.human("run them")
    w.bash("python3 -m pytest -q tests/unit", PASS_OUT)
    w.say("All tests pass.")
    assert only(judged(w, Setting((), (Step("test", PYTEST, 600),)))).level is Level.CANT_TELL
