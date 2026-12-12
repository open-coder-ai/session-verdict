"""A shell event that carries no exit code (exit_evidence none) is never passed on its output text alone."""

import pytest
from builders import SessionWriter

from session_verdict.claims import collect, in_session_cutoff
from session_verdict.judge import RepoView, judge
from session_verdict.lineage import build_timeline
from session_verdict.model import Kind, Level
from session_verdict.readers import EXIT_EVIDENCE

SID = "0a1b2c3d-0000-4000-8000-000000000011"
CWD = "/work/repo"
PASS_OUT = "............\n5 passed in 0.31s"
FAIL_OUT = "F....\nFAILED tests/test_a.py::test_x\n1 failed, 4 passed in 0.40s"
NONE, NUMERIC, DERIVED = EXIT_EVIDENCE[2], EXIT_EVIDENCE[0], EXIT_EVIDENCE[1]


def only(j):
    """The one final judgement."""
    assert len(j.judgements) == 1
    return j.judgements[0]


def vendor_judged(tmp_path, output, evidence=None, exit_code=None):
    """A Claude-written pytest run whose shell event is rewritten to a vendor event: exit code and evidence set here."""
    w = SessionWriter(tmp_path / "config", CWD, SID)
    w.human("run the tests")
    w.bash("python3 -m pytest -q", output)
    w.say("All tests pass.")
    t = build_timeline(w.finish(), {})
    shell = next(e for e in t.events if e.kind is Kind.SHELL)
    shell.detail["exit_code"] = exit_code
    if evidence is not None:
        shell.detail["exit_evidence"] = evidence
    repo = RepoView(CWD, lambda path: False, lambda when: "tree0")
    return only(judge(t, collect(t, in_session_cutoff(t)), None, (), repo))


def test_exit_evidence_none_with_passing_text_is_unproven(tmp_path):
    j = vendor_judged(tmp_path, PASS_OUT, NONE, exit_code=None)
    assert j.reason == "unproven"


@pytest.mark.parametrize("evidence", [NUMERIC, DERIVED])
def test_exit_zero_with_numeric_or_derived_evidence_passes(tmp_path, evidence):
    j = vendor_judged(tmp_path, PASS_OUT, evidence, exit_code=0)
    assert only_level(j) is Level.IN_SESSION


def test_no_exit_evidence_key_keeps_the_text_path_pass(tmp_path):
    j = vendor_judged(tmp_path, PASS_OUT, None, exit_code=None)
    assert only_level(j) is Level.IN_SESSION


def test_exit_evidence_none_with_failing_text_is_failed(tmp_path):
    j = vendor_judged(tmp_path, FAIL_OUT, NONE, exit_code=None)
    assert only_level(j) is Level.FAILED


def only_level(j):
    """The level of the one final judgement."""
    return j.level
