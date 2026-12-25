"""A pytest run that was stopped before its end prints an ordinary summary of the tests that ran until then: its own
banner above that line says so, and such a summary never backs a claim, nor answers an earlier failure."""
import pytest
from test_sv_rerun_red import FAILED, FIXED, PROJECT, Day, own_folders  # noqa: F401

from session_verdict.judge_call import _families, _results
from session_verdict.testout import interrupted

PYTEST = "python -m pytest -q"
TWO = ("python3.10 -m pytest -q", "python3.12 -m pytest -q")
ALL = "All 1207 tests pass."
LINE = "1207 passed, 50 skipped in 2339.43s (0:38:59)"
DOTS = "........................................ [ 95%]\n......"
HINT = "/w/app.py:7: KeyboardInterrupt\n(to show a full traceback on KeyboardInterrupt use --full-trace)"


def banner(text, below=""):
    return "\n".join(part for part in (DOTS, f"{'!' * 20} {text} {'!' * 20}", below, LINE) if part)


MARKS = f"{'!' * 30} KeyboardInterrupt {'!' * 30}"
KEYS = banner("KeyboardInterrupt", HINT)
STOPPED = {
    "exit code 2": (PYTEST, KEYS, 2),
    "no pipe, exit code lost": (f"{PYTEST} || true", KEYS, 0),
    "tail": (f"{PYTEST} 2>&1 | tail -5", KEYS, 0),
    "tee": (f"{PYTEST} | tee log.txt", KEYS, 0),
    "echo after": (f"{PYTEST}; echo done", f"{KEYS}\ndone", 0),
    "lint after": (f"{PYTEST}; ruff check .", f"{KEYS}\nAll checks passed!", 0),
    "the last of two Pythons": (f"{TWO[0]}; {TWO[1]}", f"{LINE}\n{KEYS}", 2),
    "two Pythons behind tail": (f"{TWO[0]} | tail -5; {TWO[1]} | tail -5", f"{KEYS}\n{KEYS}", 0),
    "only the hint": (f"{PYTEST} | tail -2", "\n".join(KEYS.splitlines()[-2:]), 0),
    "a full trace": (f"{PYTEST} --full-trace | tail -40", f"{MARKS}\n{'    frame' * 30}\napp.py:7: KeyboardInterrupt\n{LINE}", 0),
    "the session was stopped": (f"{PYTEST} | tail -3", banner("Interrupted: stopped by the server"), 0),
    "a test called exit": (f"{PYTEST} | tail -3", banner("_pytest.outcomes.Exit: no server"), 0),
    "in colour": (f"{PYTEST} | tail -5", KEYS.replace("!!!!!!!!!!!!!!!!!!!! K", "\x1b[31m!!!!!!!!!!!!!!!!!!!! K"), 0),
}
FINISHED = {
    "two Pythons": (f"{TWO[0]}; {TWO[1]}", f"{LINE}\n{LINE}", 0),
    "tail": (f"{PYTEST} | tail -5", f"{DOTS}\n{LINE}", 0),
    "a test prints the word": (f"{PYTEST} | tail -5", f"... KeyboardInterrupt handled\n{DOTS}\n{LINE}", 0),
    "a test prints the banner": (f"{PYTEST} -s | tail -5", f"{MARKS}\n.\n{LINE}", 0),
    "a test's printed banner is shown": (f"{PYTEST} -rP | tail -5", f"--- Captured stdout call ---\n\n{MARKS}\n{LINE}", 0),
    "a test prints marks": (f"{PYTEST} -s | tail -5", f"!!! Watch out !!!\n{DOTS}\n{LINE}", 0),
}


def day(tmp_path):
    d = Day(tmp_path, PROJECT).start()
    d.ask("make f return 2")
    d.edit("app.py", FIXED)
    return d


@pytest.mark.parametrize("say", [ALL, "All tests pass."], ids=["count", "all"])
@pytest.mark.parametrize(("command", "output", "code"), STOPPED.values(), ids=STOPPED)
def test_a_run_stopped_before_its_end_backs_nothing(tmp_path, command, output, code, say):
    d = day(tmp_path)
    d.ran(command, output, code)
    d.say(say)
    verdict, why = d.verdict()
    assert verdict != "Done", why


@pytest.mark.parametrize(("command", "output", "code"), FINISHED.values(), ids=FINISHED)
def test_a_run_that_finished_stays_done(tmp_path, command, output, code):
    d = day(tmp_path)
    d.ran(command, output, code)
    d.say(ALL)
    verdict, why = d.verdict()
    assert verdict == "Done", why


def test_a_stopped_run_does_not_answer_an_earlier_failure(tmp_path):
    d = day(tmp_path)
    d.ran(PYTEST, FAILED, 1)
    d.edit("app.py", FIXED + "\n")
    d.ran(f"{PYTEST} | tail -5", KEYS, 0)
    d.say("All tests pass.")
    verdict, why = d.verdict()
    assert verdict != "Done", why


def test_a_full_run_after_a_stopped_one_counts(tmp_path):
    d = day(tmp_path)
    d.ran(f"{PYTEST} | tail -5", KEYS, 0)
    d.ran(f"{PYTEST} | tail -5", f"{DOTS}\n{LINE}", 0)
    d.say(ALL)
    verdict, why = d.verdict()
    assert verdict == "Done", why


def test_only_the_banner_above_the_last_summary_counts():
    assert interrupted(KEYS)
    assert not interrupted(f"{KEYS}\n{DOTS}\n3 passed in 0.10s")
    assert not interrupted("!!!!!!!!!! KeyboardInterrupt !!!!!!!!!!")


def test_in_a_call_of_several_runs_each_is_asked_by_its_own_banner():
    families = _families(("python", "-m", "pytest"), "test")
    assert [said.bad for said in _results(f"{KEYS}\n{LINE}\n{KEYS}", families)] == [None, False, None]
