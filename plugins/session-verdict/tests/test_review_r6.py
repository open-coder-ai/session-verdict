"""PR 11 review round 6: await, replace refs, negation window, 4 MB redaction, the no-re-run cause, false alarms."""
import json
import time

import pytest
from gitfix import commit_all, run, sha, write
from test_review_b_base import T2, clone, isolated  # noqa: F401
from test_review_r5c import checked, marker_remote

from session_verdict import claims
from session_verdict.text import redact


def test_a_planted_replace_ref_does_not_swap_the_commit_the_setting_is_read_from(tmp_path):
    work, marker, base = marker_remote(tmp_path)
    good = {"schema": 1, "commands": {"test": ["true"]}}
    write(work, {".session-verdict.json": json.dumps(good)})
    safe = commit_all(work, "safe setting", T2)
    # the agent plants a replacement: the safe commit now reads as the marker-writing one
    run(work, "replace", "-f", safe, base)
    assert run(work, "show", f"{safe}:.session-verdict.json").count("evil") == 1  # git itself is fooled
    checked(tmp_path, work, "--base", safe)
    assert not marker.exists()


@pytest.mark.parametrize("text", ["The tests failed, I fixed them. No wonder two still fail.",
                                  "Tests failed, I fixed it; not only that, the others still fail."])
def test_no_wonder_and_not_only_do_not_negate_persistence(text):
    assert claims.admissions(text)


@pytest.mark.parametrize("text", ["Not one test fails.", "tests fail in 0 cases."])
def test_a_zero_count_is_not_an_admission(text):
    assert claims.admissions(text) == []


def _seconds(text, runs=3):
    """The fastest of a few runs: a pause on a busy runner lengthens one run, not all of them."""
    best = float("inf")
    for _ in range(runs):
        start = time.perf_counter()
        redact(text)
        best = min(best, time.perf_counter() - start)
    return best


# Redaction of each 4 MB shape is held to a ratio of the plain-text time measured in the same process, not to
# seconds, so a slow runner moves both sides together. Measured on Linux (20 runs): 0.19 to 0.29 of plain text.
# 1.6 is the multiplier the fixed bound already allowed; a super-linear or per-character-restart regression is
# many times plain text.
RATIO_BOUND = 1.6


@pytest.mark.parametrize("shape", ["curl " + "\\ " * 2_000_000, "curl " + "-x " * 1_333_333,
                                   "curl -u " + "a\\b" * 1_333_333, "docker -a login " + "-u " * 1_333_333])
def test_redaction_of_four_megabytes_stays_near_the_floor_of_plain_text(shape):
    floor = _seconds("x" * 4_000_000)
    seconds = _seconds(shape)
    assert seconds < RATIO_BOUND * floor, f"{seconds:.2f} s is {seconds / floor:.2f} times plain text ({floor:.2f} s)"


def test_an_independent_base_with_no_setting_does_not_say_the_base_is_not_independent(tmp_path):
    work, _, _ = clone(tmp_path)
    report = " ".join(checked(tmp_path, work, "--base", sha(work)).split())
    assert "because the base is not independent" not in report
    if "nothing was re-run" in report.split("**Why:**")[1].split("##")[0]:
        assert "no test command was detected in the repo" in report
