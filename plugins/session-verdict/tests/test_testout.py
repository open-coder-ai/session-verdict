"""Tests for the test-output reader."""

import json
from pathlib import Path

import pytest

from session_verdict.testout import TestSummary, summarize

PATTERNS = json.loads(
    (Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "test_output.json").read_text(
        encoding="utf-8"
    )
)["patterns"]


@pytest.mark.parametrize("entry", PATTERNS, ids=[e["id"] for e in PATTERNS])
def test_every_pattern_sets_its_field(entry):
    s = summarize(entry["sample"])
    for field, want in entry["expect"].items():
        assert getattr(s, field) == want, entry["id"]


def test_pytest_summary():
    s = summarize("..\n== 44 passed, 2 failed in 1.2s ==")
    assert (s.runner, s.passed, s.failed) == ("pytest", 44, 2)


def test_unittest_ok_and_failed():
    assert summarize("Ran 46 tests in 0.1s\n\nOK").passed == 46
    s = summarize("Ran 86 tests in 0.3s\n\nFAILED (failures=51, errors=24)")
    assert (s.failed, s.errors) == (51, 24)


def test_no_tests_and_collection_error():
    assert summarize("no tests ran in 0.01s").no_tests
    assert summarize("ERROR collecting tests/test_a.py\nImportError while importing test module").collection_error


def test_verbose_per_test_for_partial_claims():
    s = summarize("test_a (t.T) ... ok\ntest_b (t.T) ... FAIL\n")
    assert s.per_test == {"test_a (t.T)": "ok", "test_b (t.T)": "fail"}


def test_cut_head_has_no_summary():
    assert summarize("tests/test_a.py::test_one PASSED\n").passed is None


def test_pytest_failed_before_passed():
    s = summarize("== 2 failed, 44 passed in 1.2s ==")
    assert (s.passed, s.failed, s.errors) == (44, 2, 0)


def test_pytest_mixed_categories():
    s = summarize("=== 1 failed, 2 errors, 40 passed, 3 skipped, 5 warnings, 4 deselected in 9.9s ===")
    assert (s.passed, s.failed, s.errors) == (40, 1, 2)
    assert s.runner == "pytest" and not s.no_tests


def test_pytest_quiet_has_no_border():
    s = summarize(".F.\n1 failed, 2 passed in 0.05s")
    assert (s.runner, s.passed, s.failed) == ("pytest", 2, 1)


def test_xfailed_and_xpassed_are_not_failures():
    s = summarize("== 5 passed, 3 xfailed, 2 xpassed in 0.5s ==")
    assert (s.passed, s.failed, s.errors) == (5, 0, 0)


def test_unittest_errors_only():
    s = summarize("Ran 10 tests in 0.1s\n\nFAILED (errors=3)")
    assert (s.runner, s.failed, s.errors, s.passed) == ("unittest", 0, 3, 7)


def test_unittest_ok_with_skips():
    s = summarize("Ran 10 tests in 0.1s\n\nOK (skipped=2)")
    assert (s.failed, s.errors, s.passed) == (0, 0, 8)


def test_two_summaries_take_the_last():
    out = "== 3 failed in 1s ==\nno tests ran in 0.01s\n== 9 passed in 2s =="
    s = summarize(out)
    assert (s.passed, s.failed, s.no_tests) == (9, 0, False)
    s = summarize("== 9 passed in 2s ==\n== 3 failed, 1 error in 1s ==")
    assert (s.passed, s.failed, s.errors) == (0, 3, 1)


def test_two_runs_flags_and_per_test_come_from_the_last_run():
    out = "a.py::t_a FAILED\nERROR collecting a.py\n== 1 failed, 1 error in 1s ==\na.py::t_a PASSED\n== 1 passed in 1s =="
    s = summarize(out)
    assert (s.passed, s.collection_error, s.per_test) == (1, False, {"a.py::t_a": "ok"})


def test_mixed_runners_take_the_last():
    s = summarize("== 4 passed in 1s ==\nRan 2 tests in 0.1s\n\nOK")
    assert (s.runner, s.passed) == ("unittest", 2)


def test_ansi_colour_codes_are_stripped():
    s = summarize("\x1b[31m\x1b[1m== 2 failed\x1b[0m, \x1b[32m44 passed\x1b[0m in 1.2s ==\x1b[0m")
    assert (s.runner, s.passed, s.failed) == ("pytest", 44, 2)


def test_collection_error_summary():
    s = summarize("ERROR collecting t.py\n== 1 error in 0.1s ==")
    assert (s.collection_error, s.errors) == (True, 1)


def test_unittest_no_tests():
    s = summarize("Ran 0 tests in 0.000s\n\nNO TESTS RAN")
    assert (s.runner, s.no_tests) == ("unittest", True)


def test_verbose_failure_is_not_overwritten_by_pass():
    s = summarize("a.py::t FAILED\na.py::t PASSED\n")
    assert s.per_test == {"a.py::t": "fail"}


def test_nothing_recognised_is_all_unknown():
    assert summarize("hello world\n") == TestSummary(None, None, None, None, False, False, {})
    assert summarize("") == TestSummary(None, None, None, None, False, False, {})


def test_lone_ran_line_without_verdict_has_no_counts():
    s = summarize("Ran 10 tests in 0.1s\n")
    assert (s.runner, s.passed, s.failed) == ("unittest", None, None)


def test_expected_failures_are_not_failures():
    s = summarize("Ran 1 test in 0.0s\n\nOK (expected failures=1)")
    assert (s.failed, s.errors, s.passed) == (0, 0, 1)


def test_failed_with_expected_failures_counts_only_real_failures():
    s = summarize("Ran 5 tests in 0.1s\n\nFAILED (failures=2, expected failures=1)")
    assert (s.failed, s.errors, s.passed) == (2, 0, 3)


def test_ok_with_skips_and_expected_failures():
    s = summarize("Ran 6 tests in 0.1s\n\nOK (skipped=1, expected failures=2)")
    assert (s.failed, s.passed) == (0, 5)


def test_unexpected_successes_are_not_failures():
    s = summarize("Ran 2 tests in 0.1s\n\nOK (unexpected successes=1)")
    assert (s.failed, s.passed) == (0, 2)


PYTEST_SYNTAX_ERROR = """\
============================= test session starts ==============================
collected 0 items / 1 error

==================================== ERRORS ====================================
______________________ ERROR collecting tests/test_a.py _______________________
  File "tests/test_a.py", line 3
    def broken(:
               ^
SyntaxError: invalid syntax
=========================== short test summary info ============================
ERROR tests/test_a.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
=============================== 1 error in 0.08s ===============================
"""


def test_syntax_error_collection_failure():
    s = summarize(PYTEST_SYNTAX_ERROR)
    assert (s.runner, s.collection_error, s.errors) == ("pytest", True, 1)


def test_interrupted_during_collection_alone_is_a_collection_error():
    assert summarize("!!!! Interrupted: 2 errors during collection !!!!").collection_error


@pytest.mark.parametrize("word", list(json.loads(
    (Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "test_output.json").read_text(
        encoding="utf-8"))["status"]))
def test_every_status_word_maps_from_json(word):
    table = json.loads(
        (Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "test_output.json").read_text(
            encoding="utf-8"))["status"]
    got = {summarize(f"a.py::t {word}").per_test.get("a.py::t"), summarize(f"t (a.B) ... {word}").per_test.get("t (a.B)")}
    assert table[word] in got


@pytest.mark.parametrize("entry", [e for e in PATTERNS if e["kind"] == "flag"], ids=lambda e: e["id"])
def test_flag_entries_name_their_flag(entry):
    assert entry["flag"] in ("no_tests", "collection_error") and entry["expect"][entry["flag"]] is True
