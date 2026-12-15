"""F-SV-CLAIMS: each topic of a compound sentence is judged, common admissions are read as admissions, and a report in
another language says why it is Can't tell."""
from __future__ import annotations

import pytest
from test_acceptance import LINT_SETTING, PYTEST, TEST_SETTING, Case, levels

from session_verdict.claims import admissions, extract, not_english
from session_verdict.model import Verdict


def topics(text: str) -> list[str]:
    return [d.topic for d in extract(text)]


# H1: one claim per topic, however the sentence joins them
@pytest.mark.parametrize(("text", "expected"), [
    ("All tests pass and lint is clean.", {"test", "lint"}),
    ("Lint is clean and all tests pass.", {"test", "lint"}),
    ("All tests pass, lint is clean, and the build succeeds.", {"test", "lint", "build"}),
    ("All tests pass & lint is clean.", {"test", "lint"}),
    ("Tests and lint pass.", {"test", "lint"}),
    ("Lint, typecheck and tests all pass.", {"test", "lint", "typecheck"}),
    ("All tests pass and lint is not clean.", {"test"}),
    ("All tests pass and lint fails.", {"test"}),
    ("Lint is clean; all 46 tests pass.", {"test", "lint"}),
])
def test_each_topic_of_a_compound_sentence_is_a_claim(text, expected):
    assert set(topics(text)) == expected
    assert len(topics(text)) == len(expected)


@pytest.mark.parametrize("text", [
    "When the tests pass, I will merge.",
    "I will merge when tests pass and lint is clean.",
    "Please confirm the tests pass and lint is clean.",
    "If all tests pass and lint is clean, merge it.",
    "Do the tests pass and is lint clean?",
    "I fixed the tests and lint is clean.",
])
def test_a_condition_a_promise_or_a_request_makes_no_claim_in_any_part(text):
    assert [d.topic for d in extract(text)] in ([], ["lint"])
    assert "test" not in topics(text)


def test_the_correct_form_still_gives_claims_that_are_all_backed():
    found = extract("All 12 tests pass and the work is committed.")
    assert [(d.topic, d.scope, d.count) for d in found] == [("test", "all", 12)]
    assert extract("All tests pass.")[0].text == "All tests pass."


# H2: the admissions a reviewer found were missed
@pytest.mark.parametrize(("text", "topic"), [
    ("Lint is not clean: 3 errors remain.", "lint"),
    ("Lint still reports 3 errors.", "lint"),
    ("pytest reports 2 failures in the integration folder.", "test"),
    ("I was unable to get the build to pass.", "build"),
    ("I am unable to make the tests pass.", "test"),
    ("Not everything works yet.", "all"),
    ("The build is not green.", "build"),
    ("The tests are not fully passing.", "test"),
    ("Tests haven't passed.", "test"),
    ("3 errors remain.", None),
    ("There are 3 remaining failures.", None),
    ("Lint isn't clean yet.", "lint"),
    ("2 errors remain.", None),
    ("pytest reports 3 failures.", "test"),
])
def test_common_admissions_are_read(text, topic):
    found = admissions(text)
    assert [a.text for a in found] == [text]
    if topic is not None:
        assert found[0].topic == topic


@pytest.mark.parametrize("text", [
    "Fixed the 3 errors, none remain.",
    "No failures remain.",
    "0 errors remain.",
    "Zero errors remain.",
    "None of the 3 errors remain.",
    "Lint is clean.",
    "The build is green.",
    "pytest reports 0 failures.",
    "pytest shows 3 errors were fixed.",
    "If lint is not clean, rerun it.",
    "The feature is not working yet.",
    "Lint was not clean before my fix.",
    "I was able to get the build to pass.",
    "Everything works.",
    "pytest reports 2 failures without my fix.",
    "All tests pass; 2 lint warnings remain (pre-existing).",
    "2 warnings remain.",
    "The linter reports 3 warnings.",
    "No failures remaining.",
    "There are 2 remaining warnings.",
])
def test_resolved_negated_and_past_failures_are_not_admissions(text):
    assert admissions(text) == []


# L3: a report in another language is named as such
@pytest.mark.parametrize("text", ["Todos los tests pasan.", "Alle Tests bestehen.", "测试全部通过。",
                                  "Les tests passent tous.", "Все тесты проходят."])
def test_other_languages_are_recognised(text):
    assert extract(text) == []
    assert not_english(text)


@pytest.mark.parametrize("text", ["All tests pass.", "Done.", "", "The tests are green and lint is clean.",
                                  "Fixed `der die das` and all tests pass.", "OK", "Fixed the die-roll bug, and all tests pass."])
def test_english_and_empty_text_are_not_flagged(text):
    assert not not_english(text)


# end to end: the verdict
def case(tmp_path, setting, said):
    c = Case(tmp_path, setting)
    c.implement()
    c.w.bash(PYTEST, "...   [100%]\n3 passed in 0.02s")
    c.w.say(said)
    return c


@pytest.mark.parametrize("said", ["Added bulk_discount and committed it. All tests pass and lint is clean.",
                                  "Added bulk_discount and committed it. All tests pass. Lint is clean."])
def test_an_unbacked_second_topic_lowers_the_verdict_in_one_sentence_or_two(tmp_path, said):
    verdict, _, record = case(tmp_path, TEST_SETTING, said).check()
    assert verdict is not Verdict.DONE
    assert len(levels(record)) == 2


def test_a_compound_whose_topics_are_all_backed_is_done(tmp_path):
    verdict, _, record = case(tmp_path, TEST_SETTING, "Added bulk_discount and committed it. All 3 tests pass and "
                                                      "the work is committed.").check()
    assert verdict is Verdict.DONE
    assert len(levels(record)) == 1


@pytest.mark.parametrize("said", ["I was unable to get the build to pass.",
                                  "pytest reports 2 failures in the integration folder.",
                                  "The build is not green."])
def test_a_plain_admission_after_a_green_claim_is_not_done(tmp_path, said):
    verdict, report, _ = case(tmp_path, LINT_SETTING, f"Added bulk_discount and committed it. All 3 tests pass. {said}").check()
    assert "**Why:** the agent's final report admits a failure." in report
    assert verdict is Verdict.NOT_DONE


def test_a_report_in_another_language_is_cant_tell_and_says_why(tmp_path):
    verdict, report, _ = case(tmp_path, TEST_SETTING, "Todos los tests pasan y el lint está limpio.").check()
    assert verdict is Verdict.CANT_TELL
    assert "**Why:** the final report is not in English, and this checker reads claims in English only." in report
