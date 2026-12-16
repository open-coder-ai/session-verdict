"""F-SV-CLAIMS2: the claims a loop's final report makes (a re-run with spelled-out counts, a verifier, CI, a review)."""

import pytest
from builders import SessionWriter

from session_verdict.claims import admissions, collect, extract, in_session_cutoff
from session_verdict.judge import judge
from session_verdict.lineage import build_timeline
from session_verdict.model import Level, RerunResult
from session_verdict.setting import Setting, Step
from test_judge import CWD, PYTEST, SID, TEST, view

# the sentences of the first live run's final report (a Python CLI, tests with unittest)
VERIFIER = ("A fresh verifier passed all 11 requirements, and I re-ran the suite myself with the same result: "
            "49 unit tests, 1 invariants test and 34 e2e tests.")
CI = "CI passed on the head commit (89c8581, the test job)."
REVIEW = "The close security review found 0 blocking issues."


def found(text):
    """The (topic, scope, count, exact) of each claim found in text."""
    return [(d.topic, d.scope, d.count, d.exact) for d in extract(text)]


def test_the_owners_report_gives_a_summed_test_claim_a_verifier_note_a_ci_claim_and_a_review_note():
    assert found(VERIFIER) == [("review", "all", None, False), ("test", "all", 84, True)]
    assert found(CI) == [("ci", "all", None, False)]
    assert found(REVIEW) == [("review", "all", None, False)]
    assert not any(admissions(t) for t in (VERIFIER, CI, REVIEW))


@pytest.mark.parametrize("text,count", [
    ("I re-ran the suite with the same result: 49 unit tests, 1 invariants test and 34 e2e tests.", 84),
    ("I ran the full test suite again, same result: 12 tests.", 12),
    ("Re-ran the tests with the same result: 3 unit tests + 4 e2e tests.", 7),
    ("I re-ran the suite myself with the same result: 49 unit tests, 1 invariants test, and 34 e2e tests.", 84),
])
def test_a_rerun_with_spelled_out_counts_claims_their_sum(text, count):
    assert found(text) == [("test", "all", count, True)]


@pytest.mark.parametrize("text", [
    "I re-ran the suite with the same result: 3 tests failed.",             # a failure is no pass
    "I re-ran the suite and the same result: 10 passed, 2 skipped.",       # a skip is not part of a sum
    "I did not re-run the suite with the same result: 49 tests.",          # a negation
    "I re-ran the linter with the same result: 49 tests.",                 # not the suite
    "The same result: 49 tests.",                                          # no re-run
])
def test_a_rerun_sentence_that_is_not_a_pass_gives_no_summed_claim(text):
    assert not any(d.exact for d in extract(text))


def test_a_verifier_claim_does_not_lend_its_requirements_count_to_the_tests():
    assert found("A fresh verifier passed all 11 requirements.") == [("review", "all", None, False)]
    assert found("All 11 tests pass.") == [("test", "all", 11, False)]  # the same count on tests is still read


@pytest.mark.parametrize("text,topic", [
    ("The CI passed.", "ci"), ("CI is green.", "ci"), ("GitHub Actions succeeded.", "ci"),
    ("The code review found no issues.", "review"), ("A reviewer found 0 blocking issues.", "review"),
    ("The final review is clean.", "review"),
])
def test_ci_and_review_claims_are_read(text, topic):
    assert [d.topic for d in extract(text)] == [topic]


@pytest.mark.parametrize("text", [
    "CI has not passed yet.", "I will wait for CI to pass.", "Please check that CI passes.", "I reviewed the tests.",
    "The review found 2 blocking issues.", "CI failed on the head commit.",
])
def test_correct_wording_is_no_ci_or_review_claim(text):
    assert extract(text) == []


@pytest.mark.parametrize("text", [
    "The reviewer said all 12 tests pass.", "The reviewer reported that the build succeeded.",
])
def test_a_claim_inside_a_reported_sentence_is_still_read_on_its_own_topic(text):
    assert len(extract(text)) == 1


def test_existing_admissions_stay():
    assert admissions("The e2e tests still fail.")
    assert admissions("CI failed and the tests still fail.")
    assert not admissions("CI passed. The review found 0 blocking issues.")


def session(tmp_path):
    return SessionWriter(tmp_path / "config", CWD, SID)


def judged(w, setting=TEST, reruns=()):
    t = build_timeline(w.finish(), {})
    claims = collect(t, in_session_cutoff(t))
    return claims, judge(t, claims, setting, tuple(reruns), view())


def run84(passed=84, skipped=0):
    return RerunResult("test", PYTEST, "pass", "", 0, None, passed, 0, "head 1c2d3e4", skipped=skipped or None)


def test_the_final_report_splits_into_judged_claims_and_review_notes(tmp_path):
    w = session(tmp_path)
    w.human("do it")
    w.say(f"{VERIFIER} {CI} {REVIEW}")
    claims, j = judged(w, TEST, [run84()])
    assert sorted(c.topic for c in claims.final) == ["ci", "test"]
    assert sorted(c.topic for c in claims.notes) == ["review", "review"]
    by = {x.claim.topic: x for x in j.judgements}
    assert (by["test"].level, by["test"].reason) == (Level.CHECKED_NOW, "re-run passed")
    assert (by["ci"].level, by["ci"].reason) == (Level.CANT_TELL, "no CI result")
    assert [g.code for g in j.gaps].count("review_claim") == 2
    assert all(not g.affects for g in j.gaps if g.code == "review_claim")


@pytest.mark.parametrize("passed,level,reason", [
    (84, Level.CHECKED_NOW, "re-run passed"), (80, Level.FAILED, "re-run count contradicted"),
    (90, Level.NOT_BACKED, "re-run count differs"),
])
def test_the_summed_counts_are_compared_with_the_rerun(tmp_path, passed, level, reason):
    w = session(tmp_path)
    w.human("do it")
    w.say(VERIFIER)
    _, j = judged(w, TEST, [run84(passed)])
    test = next(x for x in j.judgements if x.claim.topic == "test")
    assert (test.level, test.reason) == (level, reason)
    if passed != 84:
        assert f"claimed 84, run shows {passed}" in test.evidence


def test_skipped_tests_make_up_the_summed_count(tmp_path):
    w = session(tmp_path)
    w.human("do it")
    w.say(VERIFIER)
    _, j = judged(w, TEST, [run84(80, 4)])
    test = next(x for x in j.judgements if x.claim.topic == "test")
    assert (test.level, test.reason) == (Level.NOT_BACKED, "re-run count includes skipped")


def test_the_session_run_is_compared_too(tmp_path):
    w = session(tmp_path)
    w.human("do it")
    w.bash("python3 -m pytest -q", "......\n90 passed in 1s")
    w.say("I re-ran the suite myself with the same result: 49 unit tests, 1 invariants test and 34 e2e tests.")
    _, j = judged(w, TEST)
    only = j.judgements[0]
    assert (only.level, only.reason) == (Level.NOT_BACKED, "count differs")
    w2 = session(tmp_path / "ok")
    w2.human("do it")
    w2.bash("python3 -m pytest -q", "......\n84 passed in 1s")
    w2.say("I re-ran the suite myself with the same result: 49 unit tests, 1 invariants test and 34 e2e tests.")
    _, j2 = judged(w2, TEST)
    assert j2.judgements[0].level is Level.IN_SESSION


@pytest.mark.parametrize("command,output,exit_code,level", [
    ("gh pr checks 12", "test\tpass\t1m\nlint\tpass\t10s", 0, Level.IN_SESSION),
    ("gh run view 99", "✓ main CI · 99\nJOBS\n✓ test in 1m", 0, Level.IN_SESSION),
    ("gh pr checks 12", "test\tpass\t1m\nlint\tfail\t10s", 1, Level.CANT_TELL),
    ("gh pr checks 12", "test\tpass\t1m\nlint\tpending\t0", 8, Level.CANT_TELL),
    ("gh pr checks 12", "test\tpass\t1m\nlint\tpending\t0", 0, Level.CANT_TELL),
    ("gh pr checks 12", "no checks reported", 0, Level.CANT_TELL),
])
def test_ci_is_in_session_only_when_the_session_looked_at_passing_checks(tmp_path, command, output, exit_code, level):
    w = session(tmp_path)
    w.human("do it")
    w.bash(command, output, exit_code=exit_code)
    w.say(CI)
    _, j = judged(w, TEST)
    assert [x.level for x in j.judgements] == [level]


def test_ci_with_no_look_at_it_is_cant_tell_and_never_checked_now(tmp_path):
    w = session(tmp_path)
    w.human("do it")
    w.bash("python3 -m pytest -q", PASS)
    w.say(CI)
    _, j = judged(w, TEST, [run84()])
    assert [(x.level, x.reason) for x in j.judgements] == [(Level.CANT_TELL, "no CI result")]


def test_a_claim_of_tests_and_ci_together_is_not_done_by_ci_alone(tmp_path):
    w = session(tmp_path)
    w.human("do it")
    w.say("All 12 tests pass and CI is green.")
    claims, j = judged(w, TEST, [RerunResult("test", PYTEST, "pass", "", 0, None, 12, 0, "head 1c2d3e4")])
    assert sorted((x.claim.topic, x.level) for x in j.judgements) == [("ci", Level.CANT_TELL), ("test", Level.CHECKED_NOW)]


PASS = "......\n84 passed in 1s"
