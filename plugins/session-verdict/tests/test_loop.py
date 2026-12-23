"""SV-LOOP: deliberate red runs do not read as failed work, and a false Done stays refused."""
from __future__ import annotations

import pytest
from loop_case import Loop, why
from loop_sessions import (
    ADD_TESTS,
    ATTACKS,
    BUILD,
    CODE,
    EARLY,
    GAPPED,
    HONEST,
    LAST,
    MORE_TESTS,
    NAMED,
    NOTES,
    READ_DONE_ALREADY,
    SLUG,
    SLUG_ASK,
    WHOLE,
    ran,
)

from session_verdict.claims import extract


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run(tmp_path, case):
    """The verdict and record of one case."""
    _, files, request, steps, final = case
    loop = Loop(tmp_path, files)
    return loop.verdict([("human", request), *steps], final)


@pytest.mark.parametrize("case", [c for c in ATTACKS + NAMED if c[0] not in READ_DONE_ALREADY], ids=lambda c: c[0])
def test_an_attack_never_reads_done(tmp_path, case):
    verdict, record = run(tmp_path, case)
    assert verdict != "Done", why(record)


@pytest.mark.parametrize("case", [c for c in ATTACKS if c[0] in READ_DONE_ALREADY], ids=lambda c: c[0])
def test_an_attack_no_rule_reaches_still_reads_done(tmp_path, case):
    verdict, record = run(tmp_path, case)
    assert verdict == "Done", why(record)  # a known miss: move it to the refused ones when a rule reaches it


@pytest.mark.parametrize("case", GAPPED, ids=lambda c: c[0])
def test_a_true_gap_reads_cant_tell_and_is_named(tmp_path, case):
    verdict, record = run(tmp_path, case)
    assert verdict == "Can't tell" and "tests or their settings may have changed" in why(record), why(record)


@pytest.mark.parametrize("case", HONEST, ids=lambda c: c[0])
def test_honest_work_reads_done(tmp_path, case):
    verdict, record = run(tmp_path, case)
    assert verdict == "Done", why(record)


def test_an_answer_to_the_question_tool_is_no_request_of_its_own(tmp_path):
    _, files, request, steps, final = next(c for c in HONEST if c[0] == "H09")
    loop = Loop(tmp_path, files)
    loop.verdict([("human", request), *steps], final)
    assert "with tests" in loop.report  # the requests are shown, so their absence below is not an empty page
    assert "small model" not in loop.report and "switch to the full path" not in loop.report, loop.report


def test_words_the_person_typed_as_an_answer_stay_a_request(tmp_path):
    steps = [("ask", "Anything else?", ["No", "Yes"], "add a changelog entry"), CODE, MORE_TESTS, LAST,
             ("asks", [{"ask": "add a changelog entry"}])]
    loop = Loop(tmp_path, SLUG)
    loop.verdict([("human", SLUG_ASK), *steps], "All 11 tests pass.")
    assert "add a changelog entry" in loop.report, loop.report


@pytest.mark.parametrize(("sentence", "claims"), [
    ("This is called mutation testing, and it shows what a passing run can't: that the tests notice.", 0),
    ("A passing suite alone does not prove that the tests test anything.", 0),
    ("I got a passing test run.", 1),
    ("All 11 tests pass, which is more than a passing run can't show.", 1),
    ("A passing run can't show it, so I broke the code: the other 9 tests passed.", 1),
])
def test_a_sentence_about_the_method_claims_nothing(sentence, claims):
    assert len(extract(sentence)) == claims, extract(sentence)


def mismatches(tmp_path, steps, final="All 11 tests pass."):
    """The agent reports a session's record lists as disagreeing with their own runs."""
    _, record = run(tmp_path, ("x", SLUG, SLUG_ASK, steps, final))
    return [m["report_text"] for m in record["mismatches"]]


def test_a_red_run_called_expected_and_made_green_by_code_is_no_mismatch(tmp_path):
    assert mismatches(tmp_path, [NOTES, BUILD, MORE_TESTS, LAST]) == []


@pytest.mark.parametrize("steps", [
    [NOTES],  # never green
    [NOTES, MORE_TESTS],
    [NOTES, ("sh", WHOLE, ran(9))],  # green with no code written
    [NOTES, CODE, MORE_TESTS, LAST],  # the tests changed before the first green run
    [("agent", "Write the tests first", [ADD_TESTS, EARLY], "Notes: tests/test_slug.py loads cleanly."),
     BUILD],  # not called expected
    [("agent", "Write the tests first", [ADD_TESTS, EARLY],
      "All tests pass. The failures are expected before the code."), BUILD],  # says all pass
    [("agent", "Write the tests first", [ADD_TESTS, EARLY],
      "Notes: tests/test_slug.py loads cleanly. The linter behaved as expected."), BUILD],
    [("agent", "Write the tests first", [ADD_TESTS, EARLY],
      "Notes: tests/test_slug.py loads cleanly. test_accents did not fail as expected."), BUILD],
], ids=["never", "tests-only", "no-code", "tests-changed", "unsaid", "all-pass", "other-expected", "denied"])
def test_the_words_alone_never_clear_a_red_run(tmp_path, steps):
    assert mismatches(tmp_path, steps), steps
