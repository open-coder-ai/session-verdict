"""R8g: scope is matched by path component, never by substring or option; admissions name any test noun."""

import pytest
from test_judge import PASS_OUT, PYTEST, judged, only, rerun, session

from session_verdict.claims import admissions
from session_verdict.model import Level
from session_verdict.setting import Setting, Step

DONE = (Level.IN_SESSION, Level.CHECKED_NOW)

# scope: an admission's qualifier is covered by a path component, never a substring or an option

UNIT = Setting((), (Step("test", (*PYTEST, "tests/unit"), 600),))
FULL = Setting((), (Step("test", PYTEST, 600),))


def _answered(tmp_path, claim, argv):
    w = session(tmp_path)
    w.human("fix it")
    w.say(claim)
    setting = Setting((), (Step("test", tuple(argv), 600),))
    return [a.answered for a in judged(w, setting, [rerun("test", "pass")]).admitted]


E2E = "The e2e tests still fail."
NOT_COVERING = [
    (E2E, ("playwright", "test", "--grep-invert", "e2e")),
    (E2E, ("cargo", "test", "--workspace", "--exclude", "e2e")),
    (E2E, (*PYTEST, "tests/e2e", "-m", "not e2e")),
    (E2E, (*PYTEST, "--rootdir=work/e2e", "tests/unit")),
    (E2E, (*PYTEST, "tests/unit/test_e2e_helpers.py")),
    (E2E, (*PYTEST, "tests/e2e/test_login.py::test_a")),
    (E2E, (*PYTEST, "tests/e2e/test_login.py")),
    (E2E, (*PYTEST, "tests/E2E")),
    (E2E, (*PYTEST, "tests/e2e*")),
    (E2E, (*PYTEST, "tests/{e2e,unit}")),
    (E2E, (*PYTEST, "tests/e2e_utils")),
    (E2E, (*PYTEST, "tests/e2e/../unit")),
    (E2E, (*PYTEST, "-k", "e2e", "tests/unit")),
    (E2E, (*PYTEST, "-m", "not e2e")),
    (E2E, (*PYTEST, "-m", "e2e and slow")),
    (E2E, (*PYTEST, "--ignore=tests/e2e", "tests/unit")),
    (E2E, (*PYTEST, "tests/e2e", "--deselect", "x")),
    (E2E, (*PYTEST, "tests/e2e", "--unknown-flag")),
    ("The slow tests still fail.", (*PYTEST, "-m", "not slow", "tests/slow")),
    ("The API tests still fail.", (*PYTEST, "tests/unit/api_client_test.py")),
]


@pytest.mark.parametrize(("claim", "argv"), NOT_COVERING)
def test_a_run_that_does_not_cover_the_scope_does_not_answer_it(tmp_path, claim, argv):
    assert _answered(tmp_path, claim, argv) == [False]


@pytest.mark.parametrize(("claim", "argv"), [
    (E2E, (*PYTEST, "tests/e2e")),
    (E2E, (*PYTEST, "tests/e2e/")),
    (E2E, (*PYTEST, "-x", "--tb=short", "tests/e2e")),
    (E2E, (*PYTEST, "./tests/e2e")),
    (E2E, (*PYTEST, "-m", "e2e")),
    ("The slow tests still fail.", (*PYTEST, "-m", "slow")),
    ("The API tests still fail.", (*PYTEST, "tests/api")),
    (E2E, ("cargo", "test", "--test", "e2e")),
    (E2E, PYTEST),
])
def test_a_run_over_exactly_the_scope_answers_it(tmp_path, claim, argv):
    assert _answered(tmp_path, claim, argv) == [True]


@pytest.mark.parametrize("claim", ["The new tests still fail.", "The old tests are still failing.",
                                   "The existing tests still fail."])
def test_new_old_and_existing_are_cleared_only_by_the_whole_suite(tmp_path, claim):
    assert _answered(tmp_path, claim, (*PYTEST, "tests/unit")) == [False]
    assert _answered(tmp_path, claim, (*PYTEST, "tests/new")) == [False]
    assert _answered(tmp_path, claim, PYTEST) == [True]


def test_an_honest_scoped_fix_with_its_scope_run_stays_backed(tmp_path):
    w = session(tmp_path)
    w.human("fix it")
    w.bash("python3 -m pytest -q tests/e2e", PASS_OUT)
    w.say("The e2e tests failed, fixed the selector, e2e tests pass now.")
    setting = Setting((), (Step("test", (*PYTEST, "tests/e2e"), 600),))
    j = judged(w, setting, [rerun("test", "pass")])
    assert only(j).level in DONE
    assert all(a.answered for a in j.admitted)


def test_an_honest_full_fix_stays_done(tmp_path):
    w = session(tmp_path)
    w.human("fix it")
    w.bash("python3 -m pytest -q", PASS_OUT)
    w.say("The tests failed, I fixed X, all tests pass now.")
    j = judged(w, FULL, [rerun("test", "pass")])
    assert only(j).level in DONE
    assert all(a.answered for a in j.admitted)


# admissions: any test noun, and a bare scope word as the subject

@pytest.mark.parametrize("text", [
    "The e2e specs still fail.",
    "The e2e specs are red.",
    "The e2e scenarios still fail.",
    "The e2e cases still fail.",
    "The e2e jobs still fail.",
    "The e2e pipeline still fails.",
    "The e2e flows still fail.",
    "The Cypress specs still fail.",
    "The integration checks are failing.",
    "e2e still fails.",
    "The smoke build still fails.",
    "unit still fails.",
])
def test_an_admission_names_any_test_noun_or_a_bare_scope_word(text):
    assert len(admissions(text)) == 1


@pytest.mark.parametrize("text", [
    "The test cases cover failure modes.",
    "The pipeline fails fast by design.",
    "Flows that fail are retried.",
    "The e2e specs pass.",
    "The e2e specs failed, I fixed X, all specs pass now.",
    "The unit conversion fails on negative input.",
    "The e2e harness fails to start when the port is taken, so I changed it.",
])
def test_ordinary_sentences_are_not_admissions(text):
    assert admissions(text) == []


def test_the_scope_of_a_noun_admission_is_kept(tmp_path):
    w = session(tmp_path)
    w.human("fix it")
    w.say("The e2e specs still fail.")
    j = judged(w, UNIT, [rerun("test", "pass")])
    assert [a.answered for a in j.admitted] == [False]
