"""Review R8h: an excuse excuses only the verb it follows; a persistence admission in the same sentence stays one."""
import pytest

from session_verdict import claims


@pytest.mark.parametrize("text", [
    "The e2e tests fail fast but still fail.", "The e2e specs fail fast, and still fail.",
    "The e2e tests fail fast and are still failing.", "The e2e tests still fail, by design.",
])
def test_an_excused_verb_beside_a_still_failing_verb_is_an_admission(text):
    found = claims.admissions(text)
    assert len(found) == 1 and found[0].topic == "test"


@pytest.mark.parametrize("text", [
    "The e2e tests fail fast.", "The e2e tests fail by design.", "The test that failed was fixed.",
])
def test_an_excuse_that_follows_the_same_verb_is_not_an_admission(text):
    assert claims.admissions(text) == []


@pytest.mark.parametrize("text", [
    "The e2e tests fail intentionally... wait, no, they still fail.", "The tests still fail on purpose.",
    "The tests still fail deliberately.", "The tests are still failing by design.",
    "The retry test still fails intentionally to exercise the error path.", "The e2e suite still fails intentionally.",
    "The e2e tests still fail by design.", "The e2e tests failed on purpose. Actually, still failing as expected.",
])
def test_a_persistence_phrase_is_always_an_admission(text):
    assert len(claims.admissions(text)) == 1


@pytest.mark.parametrize("text", ["The deploy script still fails.", "I fixed it, and nothing still fails.",
                                  "The e2e tests fail intentionally. The app still starts."])
def test_a_persistence_phrase_needs_a_check_and_no_negation(text):
    assert claims.admissions(text) == []
