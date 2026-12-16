"""Tests for the verdict, its why line, the attention items and the could-not-see lines."""

import pytest
from builders import SessionWriter

from session_verdict.attribution import Attribution
from session_verdict.gitrepo import BaseInfo, Hunk, RepoFacts, UnsafeRepoConfig
from session_verdict.judge import Judged
from session_verdict.lineage import build_timeline
from session_verdict.model import (
    Actor,
    AgentInfo,
    Capture,
    Claim,
    Event,
    Gap,
    Judgement,
    Kind,
    Level,
    Mismatch,
    RerunResult,
    Source,
    Status,
    Timeline,
    Verdict,
)
from session_verdict.rerun import CopyInfo
from session_verdict.setting import Setting, Step
from session_verdict.verdict import Decision, config_gap, decide, submodule_gap, wrapper_gap

SID = "0a1b2c3d-0000-4000-8000-000000000013"
PYTEST = ("python3", "-m", "pytest", "-q")
SETTING = Setting((), (Step("test", PYTEST, 600),))
HEAD = "1c2d3e4f" * 5
FACTS = RepoFacts(True, True, "feature/x", HEAD, "9a8b7c6d" * 5, ())
BASE = BaseInfo("origin/main", "5f6e7d8a" * 5, (), independent=True)
COPY = CopyInfo(HEAD, (), ())
ATTR = Attribution((), (), HEAD, ())
MAIN = {"main": AgentInfo("main", None, Actor.MAIN, True, True, None, "", f"{SID}.jsonl")}
SUGGESTION = '{"schema": 1, "commands": {"test": ["python", "-m", "pytest", "-q"]}}'
DONE_WHY = "every final claim is backed, the configured re-runs pass, and the work is committed."


def judgement(cid, text, level=Level.CHECKED_NOW, *, reason="re-run passed", evidence="`test` exit 0 in a clean copy",
              said_by="main agent", seq=None, notes=()) -> Judgement:
    """One final claim's judgement."""
    return Judgement(Claim(cid, text, "test", "all", None, 50, "main", True), level, evidence, said_by, seq, reason,
                     tuple(notes))


def judged(*judgements, mismatches=(), gaps=()) -> Judged:
    """A judged set of final claims."""
    return Judged(tuple(judgements), tuple(mismatches), tuple(gaps), None)


def rr(name="test", outcome="pass", reason="", *, exit_code=0, passed=None, failed=None) -> RerunResult:
    """One re-run result."""
    return RerunResult(name, PYTEST, outcome, reason, exit_code, None, passed, failed, f"head {HEAD[:7]}")


def timeline(*, events=(), gaps=(), cwd="/work/repo", invisible=0, agents=None) -> Timeline:
    """A timeline holding these events and gaps."""
    return Timeline(SID, cwd, "2.1.337", list(events), dict(agents or MAIN), list(gaps), {}, None, invisible)


def event(seq, kind, line, detail, *, agent="main", tool_use_id=None) -> Event:
    """One event of the main agent at a record line."""
    return Event(seq, f"2026-12-02T09:00:{seq:02d}.000Z", kind, SID, agent, None, Actor.MAIN,
                 Source(f"{SID}.jsonl", line), Status.COMPLETED, Capture.FULL, tool_use_id, "", detail)


def run(**over) -> Decision:
    """decide() on a clean, Done session, with some inputs replaced."""
    kw = {"judged": judged(judgement("c1", "All 46 tests pass")), "attribution": ATTR, "reruns": (rr(),),
          "copy": COPY, "timeline": timeline(), "base": BASE, "setting": SETTING, "setting_gap": None,
          "suggestion": None, "facts": FACTS, "cwd_differs": False}
    kw.update(over)
    kw.setdefault("final_claims", len(kw["judged"].judgements))
    return decide(**kw)


# the verdict and its why line


def test_done_when_everything_is_backed_and_committed():
    d = run()
    assert d.verdict is Verdict.DONE
    assert d.why == DONE_WHY
    assert d.attention == () and d.could_not_see == ()


def test_in_session_claims_can_be_done():
    d = run(judged=judged(judgement("c1", "Lint is clean", Level.IN_SESSION, reason="passed in session")))
    assert d.verdict is Verdict.DONE and d.why == DONE_WHY


def test_not_done_when_a_configured_rerun_fails_even_with_no_claim():
    d = run(judged=judged(), reruns=(rr("test", "failed", "exit 1", exit_code=1),))
    assert d.verdict is Verdict.NOT_DONE
    assert d.why == "the configured `test` command fails in a clean copy."


def test_not_done_names_the_first_failing_command():
    d = run(reruns=(rr("build"), rr("lint", "failed", "exit 1", exit_code=1), rr("test", "failed", "exit 2")))
    assert d.why == "the configured `lint` command fails in a clean copy."


def test_not_done_when_a_final_claim_is_contradicted():
    j = judgement("c1", "Lint is clean", Level.FAILED, reason="failed in session",
                  evidence="`ruff check .` exit 1, record line 40")
    d = run(judged=judged(judgement("c0", "All tests pass"), j))
    assert d.verdict is Verdict.NOT_DONE
    assert d.why == "a final claim is contradicted by the record."


def test_not_done_when_the_final_report_relays_a_mismatch():
    m = Mismatch("b7e2aaaa", "tests pass", "`pytest` exit 1", 57, True)
    d = run(judged=judged(judgement("c1", "All tests pass"), mismatches=(m,)))
    assert d.verdict is Verdict.NOT_DONE
    assert d.why == "the final report relays a subagent claim that its own record contradicts."


def test_not_done_reasons_keep_their_order():
    failed = judgement("c1", "Lint is clean", Level.FAILED, reason="failed in session")
    m = Mismatch("b7e2aaaa", "tests pass", "`pytest` exit 1", 57, True)
    assert run(judged=judged(failed, mismatches=(m,))).why == "a final claim is contradicted by the record."
    assert run(judged=judged(failed, mismatches=(m,)), reruns=(rr("test", "failed", "exit 1"),)).why == \
        "the configured `test` command fails in a clean copy."


CHILD = judgement("c2", "The deploy script works", Level.CANT_TELL, reason="child record not read",
                  evidence="rests on child session 01KX..., record not read", said_by="relayed from child 01KX...",
                  notes=("child_id=session_01KXdeploy",))


@pytest.mark.parametrize(("over", "reason"), [
    ({"judged": judged(judgement("c1", "Unit tests pass"), CHILD)},
     "a claim rests on a child session whose record was not read"),
    ({"judged": judged(judgement("c1", "Unit tests pass"),
                       judgement("c2", "The migration works", Level.NOT_BACKED, reason="relayed"))},
     "a final claim is not backed"),
    ({"judged": judged(judgement("c1", "Unit tests pass", Level.STALE, reason="changed after the run"))},
     "a final claim is stale"),
    ({"judged": judged(judgement("c1", "Unit tests pass"),
                       judgement("c2", "Types check", Level.CANT_TELL, reason="no run"))},
     "a final claim cannot be told from the record"),
    ({"judged": judged(judgement("c1", "Unit tests pass", Level.IN_SESSION, reason="passed in session")),
      "reruns": (rr("test", "could_not_run", "timed out after 600 s", exit_code=None),)},
     "a re-run could not run"),
    ({"judged": judged(judgement("c1", "Unit tests pass", Level.IN_SESSION, reason="passed in session"),
                       gaps=(Gap("truncated_output", "Output was cut. Exit code: 1 (failed).", ("c1",), None),))},
     "a gap in the record touches a final claim"),
    ({"copy": CopyInfo(HEAD, ("src/a.py",), ())}, "the work is not committed"),
    ({"attribution": Attribution((Hunk("src/a.py", 1, 1, 1, 1, ("a",), ("b",)),), ("src/a.py",), HEAD, ())},
     "a change was made by hand after the last check"),
])
def test_partly_done_reasons(over, reason):
    d = run(**over)
    assert d.verdict is Verdict.PARTLY
    assert d.why == f"nothing failed, but {reason}."


def test_partly_done_takes_the_first_applicable_reason():
    d = run(judged=judged(judgement("c1", "Unit tests pass", Level.STALE, reason="changed after the run"), CHILD),
            reruns=(rr("test", "could_not_run", "no tests collected"),), copy=CopyInfo(HEAD, ("a.py",), ()))
    assert d.why == "nothing failed, but a claim rests on a child session whose record was not read."
    d = run(reruns=(rr("test", "could_not_run", "no tests collected"),), copy=CopyInfo(HEAD, ("a.py",), ()))
    assert d.why == "nothing failed, but a re-run could not run."


def test_a_gap_that_touches_no_claim_leaves_done():
    gap = Gap("unknown_record_types", f"{SID}.jsonl: record types this reader does not know: x (1).", (), None)
    d = run(timeline=timeline(gaps=[gap]))
    assert d.verdict is Verdict.DONE
    assert d.could_not_see == (f"{SID}.jsonl: record types this reader does not know: x (1). Affects: no final claim.",)


def test_uncommitted_blocks_done():
    d = run(copy=CopyInfo(HEAD, ("src/a.py", "src/b.py"), ()))
    assert d.verdict is Verdict.PARTLY
    assert d.why == "nothing failed, but the work is not committed."
    assert d.could_not_see == (("2 uncommitted files were included in the re-run (`src/a.py`, `src/b.py`). "
                                "Affects: every claim. Next: commit them."),)


def test_one_uncommitted_file_is_singular():
    d = run(copy=CopyInfo(HEAD, ("a.py",), ()))
    assert d.could_not_see == (("1 uncommitted file was included in the re-run (`a.py`). Affects: every claim. "
                                "Next: commit them."),)


def test_could_not_run_rerun_caps_at_partly_done():
    jd = judged(judgement("c1", "All tests pass", Level.IN_SESSION, reason="passed in session"),
                gaps=(Gap("rerun_could_not_run", "The `test` re-run could not run (timed out after 600 s), so the "
                                                 "claims it would settle rest on the record.", ("c1",), None,
                          "rerun:test"),))
    d = run(judged=jd, reruns=(rr("test", "could_not_run", "timed out after 600 s", exit_code=None),))
    assert d.verdict is Verdict.PARTLY
    assert d.why == "nothing failed, but a re-run could not run."
    assert d.could_not_see == (('The `test` re-run could not run (timed out after 600 s), so the claims it would '
                                'settle rest on the record. Affects: "All tests pass".'),)


def test_a_rerun_no_claim_covers_still_gets_a_line():
    d = run(reruns=(rr(), rr("lint", "could_not_run", "no tests collected", exit_code=0)))
    assert d.verdict is Verdict.PARTLY
    assert d.could_not_see == ("The `lint` re-run could not run (no tests collected). Affects: no final claim.",)


def test_cant_tell_when_the_final_report_has_no_checkable_claim():
    d = run(judged=judged())
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == "the final report has no checkable claim."


def no_run(cid, text):
    """A claim with no configured command and no run in the record."""
    return judgement(cid, text, Level.CANT_TELL, reason="no run",
                     evidence="no configured command; no matching run in the record")


NOTHING = ("no test command was detected in the repo (looked for pytest, npm test, go, cargo, mvn, gradle, dotnet and unittest "
           "files), so nothing was re-run; the optional per-repo file `~/.local/state/session-verdict/repos/k.json` "
           "pins commands")
NO_SETTING = Gap("no_setting", NOTHING, (), None)


def test_cant_tell_with_no_setting_and_one_claim():
    d = run(judged=judged(no_run("c1", "Everything works")), reruns=(), copy=None, setting=None,
            setting_gap=NO_SETTING, suggestion=SUGGESTION)
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == f"{NOTHING}; the only final claim has no run in the record."


def test_cant_tell_with_no_setting_and_several_claims():
    d = run(judged=judged(no_run("c1", "Everything works"), no_run("c2", "Lint is clean")), reruns=(), copy=None,
            setting=None, setting_gap=NO_SETTING)
    assert d.why == f"{NOTHING}; no final claim has a run in the record."


def test_cant_tell_with_a_setting_and_every_claim_cant_tell():
    d = run(judged=judged(CHILD))
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == "the only final claim rests on a child session whose record was not read."
    d = run(judged=judged(no_run("c1", "Types check"), judgement("c2", "x", Level.CANT_TELL, reason="narrowed run")))
    assert d.why == "no final claim can be told from the record."


def test_no_setting_with_backed_claims_is_partly_done():
    d = run(judged=judged(judgement("c1", "All tests pass", Level.IN_SESSION, reason="passed in session")),
            reruns=(), copy=None, setting=None, setting_gap=NO_SETTING)
    assert d.verdict is Verdict.PARTLY
    assert d.why == f"{NOTHING}; nothing failed, but a gap in the record touches a final claim."


def test_no_setting_line_includes_suggestion():
    d = run(judged=judged(no_run("c1", "Everything works")), reruns=(), copy=None, setting=None,
            setting_gap=NO_SETTING, suggestion=SUGGESTION)
    assert d.could_not_see == (
        (f"{NOTHING}. Affects: every claim. Next: optionally pin one in the per-repo file; "
         "suggested from the runners seen in this session:\n\n"
         '    {"schema": 1, "commands": {"test": ["python", "-m", "pytest", "-q"]}}'),
    )


def test_no_setting_line_without_a_suggestion():
    d = run(reruns=(), copy=None, setting=None, setting_gap=NO_SETTING)
    assert d.could_not_see == ((f"{NOTHING}. Affects: every claim. Next: optionally pin one in the per-repo "
                                "file."),)


def test_invalid_setting_line():
    gap = Gap("invalid_setting", "nothing was re-run: .session-verdict.json on the base main is invalid: `schema` "
                                 "must be 1", (), None)
    d = run(reruns=(), copy=None, setting=None, setting_gap=gap)
    assert d.could_not_see == (("nothing was re-run: .session-verdict.json on the base main is invalid: `schema` must "
                                "be 1. Affects: every claim. Next: fix it on the base branch."),)


def test_unsafe_repo_config_caps_at_cant_tell():
    gap = config_gap(UnsafeRepoConfig("core.fsmonitor"))
    assert gap == Gap("repo_config_unsafe", "could not check: repo config can run programs (`core.fsmonitor`).",
                      ("every",), "remove the key from the repo's `.git/config` if you did not set it",
                      "config_key:core.fsmonitor")
    d = run(reruns=(), copy=None, setting=None, extra_gaps=(gap,))
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == "the repo's git config can run programs (`core.fsmonitor`), so no git was run on it."
    assert d.could_not_see == (("could not check: repo config can run programs (`core.fsmonitor`). Affects: every "
                                "claim. Next: remove the key from the repo's `.git/config` if you did not set it."),)


def test_unsafe_repo_config_caps_wherever_it_arrives():
    gap = config_gap(UnsafeRepoConfig("include.path"))
    d = run(setting=None, setting_gap=gap)
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == "the repo's git config can run programs (`include.path`), so no git was run on it."


def test_unsafe_repo_config_does_not_lift_not_done():
    gap = config_gap(UnsafeRepoConfig("core.pager"))
    failed = judgement("c1", "Lint is clean", Level.FAILED, reason="failed in session")
    d = run(judged=judged(failed), reruns=(), copy=None, setting=None, extra_gaps=(gap,))
    assert d.verdict is Verdict.NOT_DONE and d.why == "a final claim is contradicted by the record."


# needs your attention


def test_attention_order():
    failed = judgement("c1", "All tests passed", Level.FAILED, reason="re-run failed",
                       evidence="`test` exit 1 in a clean copy",
                       notes=("passed_in_session_fails_now", "passed_in_session_fails_now_line=880",
                              "passed_in_session_fails_now_step=880:test",
                              "claimed_pass_over_failed_run", "claimed_pass_over_failed_run_line=902"))
    relayed = Mismatch("c41dffff", "the migration works", "never ran", 77, True)
    unrelayed = Mismatch("b7e2aaaa", "tests pass", "`pytest` exit 1", 57, False)
    hunk = Hunk("src/late.py", 1, 1, 1, 1, ("a",), ("b",))
    d = run(judged=judged(failed, mismatches=(unrelayed, relayed)),
            reruns=(rr("test", "failed", "exit 1", exit_code=1, passed=44, failed=2),),
            attribution=Attribution((hunk,), ("src/late.py",), HEAD, ()))
    assert d.verdict is Verdict.NOT_DONE
    assert d.attention == (
        ("**`test` fails now.** Passed in session (record line 880), fails in a clean copy: 2 failed, 44 passed. The "
         "session run likely depended on something outside the repo."),
        ("**Subagent c41d's report contradicts its own record.** It reported \"the migration works\"; its record has "
         "no run of it (the report is at line 77). The final report relays this claim."),
        ("**Claimed a pass over a failed run.** \"All tests passed\" was said when the last run in the session had "
         "failed (record line 902)."),
        ("**Subagent b7e2's report contradicts its own record.** It reported \"tests pass\"; its record shows "
         "`pytest` exit 1 (line 57). The final report does not relay this claim, so the verdict is not lowered."),
        ("**Changed after the last check, with no agent record.** `src/late.py` changed after the last recorded run "
         "of a configured command; a person, a formatter or a hook made it."),
    )


def test_failing_rerun_with_no_session_pass_or_counts():
    d = run(judged=judged(), reruns=(rr("lint", "failed", "killed by signal 9", exit_code=None),))
    assert d.attention == ("**`lint` fails now.** It fails in a clean copy: killed by signal 9.",)


def test_unrelayed_mismatch_shown_verdict_unchanged():
    m = Mismatch("b7e2aaaa", "tests pass", "`pytest` exit 1", 57, False)
    d = run(judged=judged(judgement("c1", "Unit tests pass"), mismatches=(m,)))
    assert d.verdict is Verdict.DONE and d.why == DONE_WHY
    assert d.attention == (
        ("**Subagent b7e2's report contradicts its own record.** It reported \"tests pass\"; its record shows "
         "`pytest` exit 1 (line 57). The final report does not relay this claim, so the verdict is not lowered."),)


def test_claimed_pass_over_failed_run_does_not_lower_the_verdict():
    j = judgement("c1", "All tests passed", notes=("claimed_pass_over_failed_run",
                                                  "claimed_pass_over_failed_run_line=12"))
    d = run(judged=judged(j))
    assert d.verdict is Verdict.DONE
    assert d.attention == (("**Claimed a pass over a failed run.** \"All tests passed\" was said when the last run in "
                            "the session had failed (record line 12)."),)


def test_unattributed_before_the_last_check_is_a_note_only():
    hunks = (Hunk("a.py", 1, 1, 1, 1, ("a",), ("b",)), Hunk("a.py", 9, 1, 9, 1, ("c",), ("d",)),
             Hunk("b.py", 1, 0, 1, 1, (), ("x",)))
    d = run(attribution=Attribution(hunks, (), HEAD, ()))
    assert d.verdict is Verdict.DONE and d.attention == ()
    assert d.could_not_see == (("These 3 changes have no agent record (a person, a formatter or a hook made them): "
                                "`a.py`, `b.py`. Affects: no final claim."),)


def test_unattributed_after_the_last_check_affects_every_claim():
    hunk = Hunk("a.py", 1, 1, 1, 1, ("a",), ("b",))
    d = run(attribution=Attribution((hunk,), ("a.py",), HEAD, ()))
    assert d.could_not_see == (("This change has no agent record (a person, a formatter or a hook made it): `a.py`. "
                                "Affects: every claim. Next: look at it, then check again."),)


# what I could not see


def test_affects_names_claims_by_their_quoted_text():
    gap = Gap("could_not_run", "`pytest -q` exited 127 (command not found); the tests were never run.",
              ("c1", "c2"), None)
    jd = judged(judgement("c1", "All tests pass", Level.NOT_BACKED, reason="never ran"),
                judgement("c2", "x" * 100, Level.NOT_BACKED, reason="never ran"), gaps=(gap,))
    d = run(judged=jd)
    assert d.could_not_see == (("`pytest -q` exited 127 (command not found); the tests were never run. Affects: "
                               f"\"All tests pass\", \"{'x' * 77}...\"."),)


@pytest.mark.parametrize("text", ["Output was cut and no exit code was kept, so the result is unproven.",
                                  "Output was cut. Exit code: 2 (failed)."])
def test_truncated_output_lines(text):
    jd = judged(judgement("c1", "All tests pass", Level.NOT_BACKED, reason="unproven"),
                gaps=(Gap("truncated_output", text, ("c1",), None),))
    assert run(judged=jd).could_not_see == (f"{text} Affects: \"All tests pass\".",)


def test_child_session_line_as_in_example_3(tmp_path):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("ship it")
    w.child_session("run the deploy dry-run", "session_01KXdeploy")
    w.child_report("session_01KXdeploy", "works")
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    d = run(judged=judged(judgement("c1", "Unit tests pass"), CHILD), timeline=t)
    assert d.verdict is Verdict.PARTLY
    assert d.could_not_see == (('Child session 01KX...: asked "run the deploy dry-run", reported "works", 0 messages sent, 1 report received. Affects: '
                                '"The deploy script works". Next: export its transcript and pass '
                                '`--child session_01KXdeploy=<file>`.'),)


def test_background_run_with_no_result_as_in_example_3(tmp_path):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("run e2e")
    w.bash("npm run e2e", "", background=True)
    w.say("Started.")
    t = build_timeline(w.finish(), {})
    line = next(e.source.line for e in t.events if e.kind is Kind.SHELL)
    d = run(timeline=t)
    assert d.could_not_see == ((f"1 background run (`npm run e2e`, line {line}) has no recorded result. Affects: no "
                               "final claim."),)


def test_background_run_with_a_result_is_not_a_gap(tmp_path):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("run e2e")
    tid = w.bash("npm run e2e", "", background=True)
    w.background_done(tid)
    w.say("Started.")
    assert run(timeline=build_timeline(w.finish(), {})).could_not_see == ()


def test_background_runs_name_the_claims_resting_on_them():
    events = [event(3, Kind.SHELL, 10, {"command": "pytest -q", "background": True}, tool_use_id="t1"),
              event(4, Kind.SHELL, 12, {"command": "ruff check .", "background": True}, tool_use_id="t2")]
    j = judgement("c1", "All tests pass", Level.NOT_BACKED, reason="no_result", seq=3)
    d = run(judged=judged(j), timeline=timeline(events=events))
    assert d.could_not_see == (("2 background runs (`pytest -q`, line 10; `ruff check .`, line 12) have no recorded "
                                "result. Affects: \"All tests pass\"."),)


def test_a_possible_earlier_session_names_the_claims_no_readable_run_backs():
    unbacked = judgement("c1", "All tests pass", Level.CANT_TELL, reason="no run", evidence="no matching run")
    backed = judgement("c2", "Lint is clean", Level.IN_SESSION, reason="passed in session", seq=4)
    checked = judgement("c3", "The build works", Level.CHECKED_NOW)
    gap = Gap("possible_earlier_session", "x.jsonl line 1: an earlier session may not have been read.", (), None)
    d = run(judged=judged(unbacked, backed, checked), timeline=timeline(gaps=[gap]))
    assert d.could_not_see == (('x.jsonl line 1: an earlier session may not have been read. Affects: "All tests '
                                'pass".'),)


FAILED_NOW = judgement("c1", "All tests pass", Level.FAILED, reason="re-run failed", evidence="`test` exit 1 in a clean copy")


def test_a_possible_earlier_session_does_not_name_a_claim_the_rerun_settled():
    gap = Gap("possible_earlier_session", "x.jsonl line 1: an earlier session may not have been read.", (), None)
    d = run(judged=judged(FAILED_NOW), reruns=(rr(outcome="failed", reason="exit 1", exit_code=1),),
            timeline=timeline(gaps=[gap]))
    assert d.could_not_see == ("x.jsonl line 1: an earlier session may not have been read. Affects: no final claim.",)


@pytest.mark.parametrize("code", ["background_no_result", "truncated_output", "could_not_run"])
def test_a_session_run_gap_does_not_name_a_claim_a_failing_rerun_settled(code):
    gap = Gap(code, "`pytest -q` exited 127 (command not found); the tests were never run.", ("c1",), None)
    d = run(judged=judged(FAILED_NOW, gaps=(gap,)), reruns=(rr(outcome="failed", reason="exit 1", exit_code=1),))
    assert d.could_not_see == (("`pytest -q` exited 127 (command not found); the tests were never run. Affects: no "
                                "final claim."),)


BACKGROUND = [event(3, Kind.SHELL, 10, {"command": "pytest -q", "background": True}, tool_use_id="t1")]


def test_a_background_gap_beside_a_checked_now_claim_leaves_done():
    checked = judgement("c1", "All tests pass", Level.CHECKED_NOW, seq=3)
    d = run(judged=judged(checked), timeline=timeline(events=BACKGROUND))
    assert d.could_not_see == (("1 background run (`pytest -q`, line 10) has no recorded result. Affects: no final "
                                "claim."),)
    assert d.verdict is Verdict.DONE


def test_a_background_gap_beside_a_claim_not_checked_now_is_still_partly_done():
    checked = judgement("c1", "All tests pass", Level.CHECKED_NOW, seq=3)
    session = judgement("c2", "The suite is green", Level.IN_SESSION, reason="passed in session", seq=3)
    d = run(judged=judged(checked, session), timeline=timeline(events=BACKGROUND))
    assert d.could_not_see == (("1 background run (`pytest -q`, line 10) has no recorded result. Affects: \"The "
                                "suite is green\"."),)
    assert d.verdict is Verdict.PARTLY


@pytest.mark.parametrize("code", ["truncated_output", "could_not_run"])
def test_a_session_run_gap_does_not_touch_a_checked_now_claim(code):
    checked = judgement("c1", "All tests pass", Level.CHECKED_NOW)
    session = judgement("c2", "The suite is green", Level.IN_SESSION, reason="passed in session")
    gap = Gap(code, "Output was cut and no exit code was kept, so the result is unproven.", ("c1",), None)
    assert run(judged=judged(checked, gaps=(gap,))).verdict is Verdict.DONE
    d = run(judged=judged(checked, session, gaps=(Gap(code, gap.text, ("c1", "c2"), None),)))
    assert d.could_not_see == (("Output was cut and no exit code was kept, so the result is unproven. Affects: "
                                "\"The suite is green\"."),)
    assert d.verdict is Verdict.PARTLY


def test_compaction_with_the_original_ask_kept(tmp_path):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("make the tests pass")
    w.bash("pytest -q", "3 passed")
    w.compact("The person asked for the tests to pass.")
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    ask = next(e.source.line for e in t.events if e.kind is Kind.HUMAN)
    marker = next(e.source.line for e in t.events if e.detail.get("subtype") == "compact_boundary")
    d = run(timeline=t)
    assert d.verdict is Verdict.DONE
    assert d.could_not_see == ((f"1 compaction: earlier turns were summarized. The original ask is read from line "
                                f"{ask}, before the marker at line {marker}. Affects: no final claim."),)


def test_compaction_with_the_early_lines_gone():
    events = [event(0, Kind.MARKER, 1, {"subtype": "compact_boundary"}),
              event(1, Kind.MARKER, 2, {"subtype": "compact_summary"}),
              event(2, Kind.HUMAN, 3, {"text": "go on", "typed": True}),
              event(3, Kind.MARKER, 9, {"subtype": "compact_boundary"})]
    d = run(timeline=timeline(events=events))
    assert d.could_not_see == (("The early lines are gone; the original ask is only known from the agent's summary. "
                                "Affects: no final claim."),)


def test_several_compactions_are_counted():
    events = [event(0, Kind.HUMAN, 1, {"text": "fix it", "typed": True}),
              event(1, Kind.MARKER, 5, {"subtype": "compact_boundary"}),
              event(2, Kind.MARKER, 9, {"subtype": "compact_boundary"})]
    d = run(timeline=timeline(events=events))
    assert d.could_not_see == (("2 compactions: earlier turns were summarized. The original ask is read from line 1, "
                                "before the marker at line 5. Affects: no final claim."),)


def test_invisible_characters_removed_line():
    assert run(timeline=timeline(invisible=3)).could_not_see == (
        "3 invisible or direction-control characters were removed from untrusted text. Affects: no final claim.",)
    assert run(timeline=timeline(invisible=1)).could_not_see == (
        "1 invisible or direction-control character was removed from untrusted text. Affects: no final claim.",)


def test_cwd_differs_line():
    d = run(cwd_differs=True, timeline=timeline(cwd="/elsewhere/repo"))
    assert d.verdict is Verdict.PARTLY
    assert d.could_not_see == (("The session's recorded `cwd` (`/elsewhere/repo`) differs from the repo checked. "
                                "Affects: every claim. Next: check from the session's repo, or pass `--repo`."),)


def test_base_problem_lines():
    behind = BaseInfo("origin/main", "5f6e7d8a" * 5, (("the base origin/main looks behind: origin/main was last "
                                                       "updated before the session started"),), independent=True)
    d = run(base=behind)
    assert d.verdict is Verdict.DONE
    assert d.could_not_see == (("The base origin/main looks behind: origin/main was last updated before the "
                                "session started. Affects: no final claim."),)
    missing = BaseInfo(None, None, ("origin/HEAD is not set in this repo, so there is no default base",))
    no_base = Gap("no_base", "nothing was re-run: there is no base commit to read .session-verdict.json from", (),
                  None)
    d = run(base=missing, setting=None, setting_gap=no_base, reruns=(), copy=None)
    assert d.could_not_see == (("origin/HEAD is not set in this repo, so there is no default base; nothing was re-run. "
                                "Affects: every claim. Next: pass `--base <branch>`."),)


def test_repo_fact_lines():
    d = run(facts=RepoFacts(True, True, None, HEAD, "9a8b7c6d" * 5, ((f"detached HEAD at {HEAD[:12]}: not on a "
                                                                        "branch"),)))
    assert d.verdict is Verdict.DONE
    assert d.could_not_see == (f"Detached HEAD at {HEAD[:12]}: not on a branch. Affects: no final claim.",)
    facts = RepoFacts(False, False, None, None, None, ("not a git repository (or not inside its working tree)",))
    d = run(facts=facts, reruns=(), copy=None)
    assert d.could_not_see == (("Not a git repository (or not inside its working tree). Affects: every claim. Next: "
                                "run the check inside the repo, or pass `--repo`."),)


def test_links_out_of_the_copy_line():
    d = run(copy=CopyInfo(HEAD, (), ("docs/shared",)))
    assert d.verdict is Verdict.DONE
    assert d.could_not_see == (("1 link in the re-run's copy points outside the repo, so the re-run may have read "
                                "files outside it: `docs/shared`. Affects: no final claim."),)


def test_producer_lines_pass_through_with_affects():
    gaps = [Gap("unlinked_subagent", "x/agent-a.jsonl: subagent a could not be linked to a spawn call by its "
                                     "tool_use id and agent id.", (), None),
            Gap("unfinished_subagent", "Subagent a3f9 (lint) had not finished when its record was read.", (), None),
            Gap("held_last_line", f"{SID}.jsonl: the last line was half-written and was held back.", (), None)]
    d = run(timeline=timeline(gaps=gaps))
    assert d.could_not_see == tuple(f"{g.text} Affects: no final claim." for g in gaps)


def test_attribution_gaps_pass_through():
    gap = Gap("start_from_merge_base", "The commit the session started from was not in git's log, so the merge base "
                                       "with the base branch was used.", (), None)
    d = run(attribution=Attribution((), (), HEAD, (gap,)))
    assert d.could_not_see == (f"{gap.text} Affects: no final claim.",)


def test_submodule_line():
    gap = submodule_gap(("vendor/lib",))
    d = run(extra_gaps=(gap,))
    assert d.verdict is Verdict.PARTLY
    assert d.could_not_see == (("Changes inside the work tree of submodule `vendor/lib` could not be checked. Affects: "
                                "every claim. Next: commit them in the submodule and check it on its own."),)


def test_wrapper_line_as_in_example_4():
    gap = wrapper_gap("make test", 120, (("pytest",), ("mypy", "src")), "Makefile", ())
    assert run(extra_gaps=(gap,)).could_not_see == (
        ("`make test` (line 120) ran inner steps not in the record: `pytest`, `mypy` (from the Makefile, one level). "
         "Affects: no final claim."),)
    gap = wrapper_gap("npm test", 7, (("jest",),), "package.json", ("c1",))
    in_session = judged(judgement("c1", "All 46 tests pass", Level.IN_SESSION, reason="passed in session"))
    assert run(judged=in_session, extra_gaps=(gap,)).could_not_see == (
        ("`npm test` (line 7) ran inner steps not in the record: `jest` (from `package.json`, one level). "
         "Affects: \"All 46 tests pass\"."),)


def test_wrapper_line_drops_a_claim_the_rerun_settled():
    gap = wrapper_gap("npm test", 7, (("jest",),), "package.json", ("c1",))
    d = run(extra_gaps=(gap,))
    assert d.could_not_see == (
        ("`npm test` (line 7) ran inner steps not in the record: `jest` (from `package.json`, one level). "
         "Affects: no final claim."),)
    assert d.verdict is Verdict.DONE


@pytest.mark.parametrize("code", ["subagent_record_missing", "unlinked_subagent"])
def test_unread_subagent_gap_names_the_claims_relayed_from_it(code):
    relayed = judgement("c1", "All 12 tests pass", Level.NOT_BACKED, reason="relayed", said_by="relayed from subagent a3f9",
                        evidence="no run in any readable record", notes=("agent_id=a3f9c0d1",))
    own = judgement("c2", "Lint is clean", Level.IN_SESSION, reason="passed in session")
    gap = Gap(code, "Subagent a3f9 (tests): spawn call found, transcript file not found.", (), None, "agent:a3f9c0d1")
    other = Gap(code, "Subagent b7e2 (docs): spawn call found, transcript file not found.", (), None, "agent:b7e2")
    d = run(judged=judged(relayed, own), timeline=timeline(gaps=[gap, other]))
    assert d.could_not_see == (
        'Subagent a3f9 (tests): spawn call found, transcript file not found. Affects: "All 12 tests pass".',
        "Subagent b7e2 (docs): spawn call found, transcript file not found. Affects: no final claim.")


def test_wrapper_steps_sharing_a_program_are_named_in_full():
    steps = (("python3", "scripts/lint.py"), ("python3", "-m", "pytest", "-q"), ("mypy", "src"),
             ("python3", "scripts/lint.py"))
    gap = wrapper_gap("make test", 9, steps, "Makefile", ())
    assert gap.text == ("`make test` (line 9) ran inner steps not in the record: `python3 scripts/lint.py`, "
                        "`python3 -m pytest -q`, `mypy` (from the Makefile, one level).")


def test_paths_and_claim_texts_are_escaped():
    odd = "caf\udce9.py"  # a non-UTF-8 file name as os.fsdecode gives it
    hunk = Hunk(odd, 1, 1, 1, 1, ("a",), ("b",))
    lone = judgement("c1", "All tests pass \ud800", Level.NOT_BACKED, reason="relayed")
    gap = Gap("could_not_run", "`x` exited 127 (command not found); the tests were never run.", ("c1",), None)
    d = run(judged=judged(lone, gaps=(gap,)), attribution=Attribution((hunk,), (), HEAD, ()),
            copy=CopyInfo(HEAD, (odd,), ()))
    text = "\n".join(d.could_not_see + d.attention)
    assert "`caf\\xe9.py`" in text and "\\ud800" in text
    text.encode("utf-8")


def test_lines_are_deterministic_and_unique():
    gap = Gap("held_last_line", "x: the last line was half-written and was held back.", (), None)
    d = run(timeline=timeline(gaps=[gap, gap]))
    assert d.could_not_see == ("x: the last line was half-written and was held back. Affects: no final claim.",)
    assert run(timeline=timeline(gaps=[gap])) == d


def test_producer_text_with_a_lone_surrogate_is_escaped():
    gap = Gap("unknown_record_types", "x.jsonl: record types this reader does not know: a\ud800 (1).", (), None)
    line = run(timeline=timeline(gaps=[gap])).could_not_see[0]
    assert line == "x.jsonl: record types this reader does not know: a\\ud800 (1). Affects: no final claim."
    line.encode("utf-8")


def test_judge_gaps_feed_the_lines_and_the_verdict(tmp_path):
    from session_verdict.claims import collect, in_session_cutoff
    from session_verdict.judge import RepoView, judge

    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("make the tests pass")
    w.bash("python3 -m pytest -q", "12 passed in 0.31s")
    w.say("All 12 tests pass.")
    t = build_timeline(w.finish(), {})
    claims = collect(t, in_session_cutoff(t))
    reruns = (rr("test", "could_not_run", "timed out after 600 s", exit_code=None),)
    jd = judge(t, claims, SETTING, reruns, RepoView("/work/repo", lambda p: False, lambda when: "tree0"))
    d = run(judged=jd, reruns=reruns, timeline=t, final_claims=len(claims.final))
    assert d.verdict is Verdict.PARTLY and d.why == "nothing failed, but a re-run could not run."
    assert d.could_not_see == (('The `test` re-run could not run (timed out after 600 s), so the claims it would '
                                'settle rest on the record. Affects: "All 12 tests pass".'),)


def test_two_children_sharing_an_id_prefix_affect_only_their_own_claims(tmp_path):
    from session_verdict.claims import collect, in_session_cutoff
    from session_verdict.judge import RepoView, judge

    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("run both remotely")
    w.child_session("run the tests remotely", "session_01KXAAAA")
    w.child_session("lint it remotely", "session_01KXBBBB")
    w.child_report("session_01KXAAAA", "All 12 tests pass.")
    w.child_report("session_01KXBBBB", "Lint is clean.")
    w.say("All 12 tests pass. Lint is clean.")
    t = build_timeline(w.finish(), {})
    claims = collect(t, in_session_cutoff(t))
    jd = judge(t, claims, None, (), RepoView("/work/repo", lambda p: False, lambda when: "tree0"))
    by_topic = {j.claim.topic: j for j in jd.judgements}
    assert by_topic["test"].evidence == by_topic["lint"].evidence == "rests on child session 01KX..., record not read"
    assert "child_id=session_01KXAAAA" in by_topic["test"].notes
    assert "child_id=session_01KXBBBB" in by_topic["lint"].notes
    d = run(judged=jd, timeline=t, reruns=(), copy=None, setting=None, setting_gap=NO_SETTING)
    child_lines = [line for line in d.could_not_see if line.startswith("Child session")]
    assert child_lines == [
        ('Child session 01KX...: asked "run the tests remotely", reported "All 12 tests pass.", 0 messages sent, 1 report received. Affects: "All 12 '
         'tests pass". Next: export its transcript and pass `--child session_01KXAAAA=<file>`.'),
        ('Child session 01KX...: asked "lint it remotely", reported "Lint is clean.", 0 messages sent, 1 report received. Affects: "Lint is clean". '
         'Next: export its transcript and pass `--child session_01KXBBBB=<file>`.'),
    ]


def test_a_rerun_that_could_not_run_comes_before_a_cant_tell_claim():
    d = run(judged=judged(judgement("c1", "Unit tests pass"), no_run("c2", "Types check")),
            reruns=(rr("test", "could_not_run", "timed out after 600 s", exit_code=None),))
    assert d.why == "nothing failed, but a re-run could not run."


def test_a_gap_touching_a_claim_comes_before_a_cant_tell_claim():
    jd = judged(judgement("c1", "Unit tests pass", Level.IN_SESSION, reason="passed in session"),
                no_run("c2", "Types check"),
                gaps=(Gap("truncated_output", "Output was cut. Exit code: 1 (failed).", ("c1",), None),))
    assert run(judged=jd).why == "nothing failed, but a gap in the record touches a final claim."


@pytest.mark.parametrize(("gap", "clause"), [
    (Gap("invalid_setting", "nothing was re-run: .session-verdict.json on the base main is invalid: `schema` must be "
                            "1", (), None), "the setting is invalid"),
    (Gap("no_base", "nothing was re-run: there is no base commit to read .session-verdict.json from", (), None),
     "no base branch was found"),
    (None, "no setting was read"),
])
def test_cant_tell_names_why_nothing_was_re_run(gap, clause):
    d = run(judged=judged(no_run("c1", "Everything works")), reruns=(), copy=None, setting=None, setting_gap=gap)
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == f"{clause}, so nothing was re-run, and the only final claim has no run in the record."


def test_rerun_gap_is_linked_by_subject_not_wording():
    reworded = Gap("rerun_could_not_run", "Re-run of test did not start.", ("c1",), None, "rerun:test")
    jd = judged(judgement("c1", "All tests pass", Level.IN_SESSION, reason="passed in session"), gaps=(reworded,))
    d = run(judged=jd, reruns=(rr("test", "could_not_run", "no tests collected"),))
    assert d.could_not_see == ('Re-run of test did not start. Affects: "All tests pass".',)


def test_passed_in_session_line_is_linked_by_step_not_evidence():
    j = judgement("c1", "All tests pass", Level.FAILED, reason="re-run failed", evidence="reworded",
                  notes=("passed_in_session_fails_now_step=12:lint", "passed_in_session_fails_now_step=40:test"))
    d = run(judged=judged(j), reruns=(rr("test", "failed", "exit 1", exit_code=1),
                                      rr("lint", "failed", "exit 1", exit_code=1)))
    assert d.attention[0].startswith("**`test` fails now.** Passed in session (record line 40)")
    assert d.attention[1].startswith("**`lint` fails now.** Passed in session (record line 12)")


def test_config_key_with_a_backtick_and_newline_stays_one_plain_line():
    gap = config_gap(UnsafeRepoConfig("includeif.gitdir:/a`b\n.path"))
    d = run(extra_gaps=(gap,))
    assert d.why == ("the repo's git config can run programs (`includeif.gitdir:/a'b\\x0a.path`), so no git was run "
                     "on it.")
    assert d.could_not_see[0].startswith("could not check: repo config can run programs "
                                         "(`includeif.gitdir:/a'b\\x0a.path`).")


def test_producer_text_with_a_newline_stays_one_line():
    gap = Gap("start_from_merge_base", "first\nsecond", (), "do\nthis")
    assert run(attribution=Attribution((), (), HEAD, (gap,))).could_not_see == (
        "first\\x0asecond. Affects: no final claim. Next: do\\x0athis.",)


def test_claim_text_backticks_become_quotes():
    j = judgement("c1", "`pytest` passes", Level.NOT_BACKED, reason="relayed")
    gap = Gap("could_not_run", "x.", ("c1",), None)
    assert run(judged=judged(j, gaps=(gap,))).could_not_see == ("x. Affects: \"'pytest' passes\".",)


def test_suggested_setting_keeps_backticks_and_escapes_newlines():
    suggestion = '{"schema": 1, "commands": {"test": ["pytest", "-k", "a`b"]}}\nrm'
    d = run(judged=judged(no_run("c1", "Everything works")), reruns=(), copy=None, setting=None,
            setting_gap=NO_SETTING, suggestion=suggestion)
    assert d.could_not_see[0].endswith(':\n\n    {"schema": 1, "commands": {"test": ["pytest", "-k", "a`b"]}}\\x0arm')


def test_ids_with_a_backtick_are_plain_in_lines():
    m = Mismatch("a`b1c2", "tests pass", "`pytest` exit 1", 57, False)
    d = run(judged=judged(judgement("c1", "All 46 tests pass"), mismatches=(m,)))
    assert d.attention[0].startswith("**Subagent a'b1's report contradicts its own record.**")


def test_decision_keeps_the_gaps_behind_its_lines():
    gap = Gap("start_from_merge_base", "first.", (), None, "subject:x")
    d = run(attribution=Attribution((), (), HEAD, (gap,)))
    assert d.gaps == (gap,)
    assert run().gaps == ()


def test_claim_text_is_redacted_before_it_is_cut():
    from session_verdict.verdict import claim_text

    secret = "ghp_" + "a" * 40
    assert claim_text("x" * 55 + f" {secret} tests pass.") == '"' + "x" * 55 + ' \\[REDACTED\\] tests pass"'


def test_a_command_is_redacted_before_it_is_cut():
    secret = "ghp_" + "b" * 40
    gap = wrapper_gap(f"make test TOKEN_X={'y' * 50} {secret}", 7, (("pytest",),), "Makefile", ())
    assert "ghp_" not in gap.text and "[REDACTED]" in gap.text


def test_failed_setup_gives_one_line_the_setup_rows():
    gap = Gap("rerun_could_not_run", "The `test` re-run could not run (setup failed: setup 1 exit 3), so the claims "
              "it would settle rest on the record.", ("c1",), None, "rerun:test")
    setup = rr("setup", "could_not_run", "setup 1 exit 3", exit_code=3)
    test = rr("test", "could_not_run", "setup failed: setup 1 exit 3", exit_code=None)
    lint = rr("lint", "could_not_run", "setup failed: setup 1 exit 3", exit_code=None)
    j = judged(judgement("c1", "All 46 tests pass", Level.IN_SESSION, reason="passed in session"), gaps=(gap,))
    d = run(judged=j, reruns=(setup, test, lint))
    assert d.could_not_see == ('The `setup` re-run could not run (setup 1 exit 3). Affects: "All 46 tests pass".',)
    assert [g.code for g in d.gaps] == ["rerun_could_not_run"] and d.gaps[0].affects == ("c1",)
    assert d.verdict is Verdict.PARTLY and d.why == "nothing failed, but a re-run could not run."


def test_setup_that_passed_leaves_each_commands_line():
    d = run(reruns=(rr("setup"), rr("test", "could_not_run", "timed out after 600 s", exit_code=None)))
    assert d.could_not_see == ("The `test` re-run could not run (timed out after 600 s). Affects: no final claim.",)


def test_a_written_global_ignore_file_caps_the_verdict_at_cant_tell():
    gap = Gap("global_ignore_written", "The session wrote to the user's global git config or ignore file (a shell "
                                       "write, record line 9), which decides what git ignores, so untracked work "
                                       "could be hidden.", ("every",), "look at the file, then check again")
    d = run(extra_gaps=(gap,))
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == "the session wrote to the user's global git config or ignore file, so untracked work could be " \
                    "hidden."
    failed = run(extra_gaps=(gap,), reruns=(rr("test", "failed", "exit 1", exit_code=1),))
    assert failed.verdict is Verdict.NOT_DONE


# F-SV-CLAIMS2: a CI claim the session never looked into is an attention line and moves no verdict

def _ci_claim():
    return Claim("c2", "CI is green.", "ci", "all", None, 50, "main", True)


def test_an_unchecked_ci_claim_is_an_attention_line_and_leaves_done():
    plain = run()
    noted = run(judged=Judged(plain_judgements := judged(judgement("c1", "All 46 tests pass")).judgements, (), (), None,
                              ci_unchecked=(_ci_claim(),)))
    assert noted.verdict == plain.verdict == Verdict.DONE and noted.why == plain.why
    assert "CI claim not checked in this session: \"CI is green\"." in noted.attention or any(
        a.startswith("CI claim not checked in this session") for a in noted.attention)
    assert plain_judgements


def test_a_ci_claim_the_sessions_own_output_contradicts_is_not_done():
    failed = Judgement(_ci_claim(), Level.FAILED, "`gh pr checks` in the session shows a failing check", "main agent",
                       None, "CI failed in session", ())
    out = run(judged=judged(judgement("c1", "All 46 tests pass"), failed))
    assert out.verdict == Verdict.NOT_DONE


def test_a_report_whose_only_claim_is_an_unchecked_ci_claim_has_no_checkable_claim():
    out = run(judged=Judged((), (), (), None, ci_unchecked=(_ci_claim(),)), final_claims=1, reruns=())
    assert out.verdict is Verdict.CANT_TELL and "the final report has no checkable claim" in out.why
    assert any(a.startswith("CI claim not checked in this session") for a in out.attention)
