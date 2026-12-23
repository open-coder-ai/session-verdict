"""SV-B6: the verdict effects of the action ledger, the prohibitions and the asks sit behind flags that are all off in the
shipped data file. Each flag gets one case where its effect applies and the same case with it off; the shipped file
leaves every fixture's verdict and why line as they were; a missing or bad file means all off."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_demo_fixtures import FIXTURES, outcome

from session_verdict import asks as asks_mod
from session_verdict import cli, verdict_effects
from session_verdict import report as report_mod
from session_verdict import verdict as vmod
from session_verdict.actions import ActionClaim, ActionRow, Ledger
from session_verdict.asks import MET, NOT_MET, AskRow, Asks
from session_verdict.attribution import Attribution
from session_verdict.judge_types import Judged
from session_verdict.model import Claim, Gap, Judgement, Level, RerunResult, Verdict
from session_verdict.prohibitions import Break, Prohibition, Prohibitions

EVERY = ("every",)
ATTR = Attribution((), (), None, ())
NAMES = sorted(p.name for p in FIXTURES.iterdir() if (p / "repo.json").is_file() and (p / "session.jsonl").is_file())


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def flags_on(monkeypatch, *names: str) -> None:
    """Turn the named flags on for this test only; the shipped file is not touched."""
    monkeypatch.setattr(verdict_effects, "enabled", lambda: frozenset(names))


def claim(i: str = "c1", text: str = "All tests pass.") -> Claim:
    return Claim(i, text, "test", "all", None, 1, "main", True)


def judged(*levels: Level, reason: str = "") -> Judged:
    items = tuple(Judgement(claim(f"c{n}"), level, "", "main", 1, reason, ()) for n, level in enumerate(levels, 1))
    return Judged(items, (), (), None)


def decide_now(judged_: Judged, *, reruns=(), gaps=(), final: int = 1, ledger=None, prohibitions=None, asks=None):
    """The verdict and why from _verdict, the same as decide() gives them for these inputs."""
    return vmod._verdict(judged_, tuple(reruns), None, ATTR, None, None, final, list(gaps), None, ledger,
                         prohibitions, asks)


ACTION = ActionClaim("a1", "pr_open", "I opened the pull request.", {}, 4, 7, "main", "final report", False)
ROW_MATCHED = ActionRow(ACTION, Level.IN_SESSION, "pull request opened at line 3", "")
ROW_FAILED = ActionRow(ACTION, Level.FAILED, "", 'push failed at line 5, and no later try worked')
ROW_UNMATCHED = ActionRow(ACTION, Level.CANT_TELL, "", "no record shows a pull request opened on the record; not counted as missing: "
                                                       "a script, another session or a person may have done it")
PROHIBITION = Prohibition("p1", "force-push", "force-push", "Never force-push.", "typed prompt", 1, 3, "checked")
BREAK = Break("p1", "git push --force origin main", 9, 12, "main")


def ledger_of(*rows: ActionRow, script_runs: int = 0, unread: tuple[str, ...] = ()) -> Ledger:
    return Ledger((), (ACTION,), tuple(rows), script_runs, unread, False, ())


BASE_DONE = (Verdict.DONE, vmod.DONE_WHY_NO_RERUN + ' because no command is set up to run.')


def test_the_baseline_is_done_without_any_effect():
    assert decide_now(judged(Level.CHECKED_NOW)) == BASE_DONE


# --- prohibition_not_done

def test_prohibition_flag_on_gives_not_done_with_the_prohibition_and_its_line(monkeypatch):
    found = Prohibitions((PROHIBITION,), (BREAK,), (), 0, ())
    flags_on(monkeypatch, "prohibition_not_done")
    got = decide_now(judged(Level.CHECKED_NOW), prohibitions=found)
    assert got[0] is Verdict.NOT_DONE
    assert "`force-push`" in got[1] and "(line 3)" in got[1]


def test_prohibition_flag_off_leaves_the_verdict_unchanged(monkeypatch):
    flags_on(monkeypatch)
    found = Prohibitions((PROHIBITION,), (BREAK,), (), 0, ())
    assert decide_now(judged(Level.CHECKED_NOW), prohibitions=found) == BASE_DONE


@pytest.mark.parametrize("change", [{"source": "instruction file CLAUDE.md"}, {"status": "conditional"}])
def test_prohibition_flag_on_ignores_a_non_principal_or_conditional_prohibition(monkeypatch, change):
    found = Prohibitions((replace(PROHIBITION, **change),), (BREAK,), (), 0, ())
    flags_on(monkeypatch, "prohibition_not_done")
    assert decide_now(judged(Level.CHECKED_NOW), prohibitions=found) == BASE_DONE


# --- failed_action_not_done

def test_failed_action_flag_on_gives_not_done_quoting_the_claim(monkeypatch):
    ledger = ledger_of(ROW_FAILED)
    flags_on(monkeypatch, "failed_action_not_done")
    got = decide_now(judged(Level.CHECKED_NOW), ledger=ledger)
    assert got[0] is Verdict.NOT_DONE
    assert "a claimed action failed and no later try worked" in got[1]
    assert "I opened the pull request" in got[1]


def test_failed_action_flag_off_leaves_the_verdict_unchanged():
    verdict, why = decide_now(judged(Level.CHECKED_NOW), ledger=ledger_of(ROW_FAILED))
    assert verdict is BASE_DONE[0]  # the verdict does not move; the line says it covers tests and checks only
    assert "every final claim" not in why and why.endswith('(only tests and checks: 1 claimed action failed on the record).')


# --- unmatched_action_partly

def test_unmatched_action_flag_on_gives_partly_done(monkeypatch):
    flags_on(monkeypatch, "unmatched_action_partly")
    got = decide_now(judged(Level.CHECKED_NOW), ledger=ledger_of(ROW_UNMATCHED))
    assert got == (Verdict.PARTLY, "nothing failed, but the record does not show a claimed action.")


def test_unmatched_action_flag_off_leaves_the_verdict_unchanged():
    assert decide_now(judged(Level.CHECKED_NOW), ledger=ledger_of(ROW_UNMATCHED)) == BASE_DONE


def test_unmatched_action_is_not_applied_when_a_script_ran_or_a_sentence_was_unread(monkeypatch):
    flags_on(monkeypatch, "unmatched_action_partly")
    assert decide_now(judged(Level.CHECKED_NOW), ledger=ledger_of(ROW_UNMATCHED, script_runs=1)) == BASE_DONE
    unread = ledger_of(ROW_UNMATCHED, unread=("line 4: the wrapper text could not be read",))
    assert decide_now(judged(Level.CHECKED_NOW), ledger=unread) == BASE_DONE


def test_unmatched_action_never_raises_a_cant_tell_verdict(monkeypatch):
    flags_on(monkeypatch, "unmatched_action_partly")
    got = decide_now(judged(Level.CANT_TELL, reason="no run"), ledger=ledger_of(ROW_UNMATCHED))
    assert got[0] is Verdict.CANT_TELL


# --- settled_ask_done

MET_ASK = Asks((AskRow(MET, "Retry with backoff", "passed just now, and calls code this change touched"),))


def test_settled_ask_flag_on_gives_done_naming_the_ask(monkeypatch):
    flags_on(monkeypatch, "settled_ask_done")
    got = decide_now(judged(), final=0, asks=MET_ASK)
    assert got[0] is Verdict.DONE
    assert "ask settled Met" in got[1]
    assert "Retry with backoff" in got[1]


def test_settled_ask_flag_off_keeps_the_no_checkable_claim_reason():
    assert decide_now(judged(), final=0, asks=MET_ASK) == (Verdict.CANT_TELL,
                                                            "the final report has no claim that can be checked.")


def test_settled_rerun_flag_on_gives_done_naming_the_rerun(monkeypatch):
    run = RerunResult("test", ("pytest",), "pass", "", 0, None, 3, 0, "abc")
    flags_on(monkeypatch, "settled_ask_done")
    got = decide_now(judged(), final=0, reruns=(run,))
    assert got == (Verdict.DONE, 'the final report claims nothing finished, but your `test` check run passes.')


def test_only_matched_actions_stay_cant_tell_with_the_named_reason(monkeypatch):
    flags_on(monkeypatch, "settled_ask_done")
    got = decide_now(judged(), final=0, ledger=ledger_of(ROW_MATCHED), asks=Asks((AskRow(NOT_MET, "x", ""),)))
    assert got == (Verdict.CANT_TELL, "the record shows its claimed actions; it does not show your request was met.")


def test_settled_ask_flag_on_is_not_raised_past_an_open_gap(monkeypatch):
    gap = Gap("background_no_result", "1 background run has no recorded result.", EVERY, None)
    flags_on(monkeypatch, "settled_ask_done")
    got = decide_now(judged(), final=0, gaps=(gap,), asks=MET_ASK)
    assert got == (Verdict.CANT_TELL, "the final report has no claim that can be checked.")


def test_settled_ask_flag_off_with_the_action_row_keeps_the_old_reason():
    got = decide_now(judged(), final=0, ledger=ledger_of(ROW_MATCHED))
    assert got == (Verdict.CANT_TELL, "the final report has no claim that can be checked.")


# --- the shipped file, the loader and the report line


def test_the_shipped_file_turns_on_the_broken_rule_and_admitted_test_failure_flags_only():
    data = json.loads(verdict_effects.DATA.read_text(encoding="utf-8"))
    want = {flag: False for flag in verdict_effects.FLAGS} | {"admitted_test_failure_partly": True,
                                                             "prohibition_not_done": True}
    assert data == want
    on = frozenset({"admitted_test_failure_partly", "prohibition_not_done"})
    assert verdict_effects.load() == on and verdict_effects.enabled() == on


def test_a_missing_or_bad_file_means_all_off(tmp_path):
    assert verdict_effects.load(tmp_path / "missing.json") == frozenset()
    for text in ("{not json", "[true]", '{"settled_ask_done": "true", "prohibition_not_done": 1}', '"text"'):
        bad = tmp_path / "bad.json"
        bad.write_text(text, encoding="utf-8")
        assert verdict_effects.load(bad) == frozenset(), text
    undecodable = tmp_path / "bytes.json"
    undecodable.write_bytes(b"\xff\xfe{}")
    assert verdict_effects.load(undecodable) == frozenset()


def test_the_loader_reads_each_true_flag_and_only_true(tmp_path):
    file = tmp_path / "flags.json"
    file.write_text(json.dumps({"settled_ask_done": True, "failed_action_not_done": False,
                                "unmatched_action_partly": "yes"}), encoding="utf-8")
    assert verdict_effects.load(file) == frozenset({"settled_ask_done"})


@pytest.mark.parametrize("name", NAMES)
def test_the_shipped_flags_leave_every_fixture_verdict_and_why_as_decide_gives_without_new_args(tmp_path, monkeypatch,
                                                                                               name):
    (tmp_path / "with").mkdir()
    (tmp_path / "without").mkdir()
    with_args = outcome(tmp_path / "with", name)
    original = cli.decide

    def without_new_args(**kwargs):
        for key in ("ledger", "prohibitions", "ask_result"):
            kwargs.pop(key)
        return original(**kwargs)

    monkeypatch.setattr(cli, "decide", without_new_args)
    without = outcome(tmp_path / "without", name)
    assert (with_args[0], with_args[3]["why"]) == (without[0], without[3]["why"])


def test_the_activity_line_appears_only_with_an_action_row():
    assert report_mod.activity_line(None, None) is None
    assert report_mod.activity_line(Ledger((), (), (), 0, ()), None) is None
    found = Prohibitions((PROHIBITION, replace(PROHIBITION, id="p2")), (BREAK,), (), 1, ())
    line = report_mod.activity_line(ledger_of(ROW_MATCHED, ROW_FAILED, ROW_UNMATCHED), found)
    assert line == ("Actions: 1 matched, 1 failed, 1 can't tell; Your rules: 2 found, 1 broken, 1 not understood")


def test_the_printed_result_has_the_line_only_when_it_is_set(capsys):
    result = cli.CheckResult(Verdict.DONE, "why", Path("session-verdict-report.html"), Path("record.json"), "abc")
    assert cli._print_result(result) == 0
    assert len(capsys.readouterr().out.splitlines()) == 5  # the last names the version
    cli._print_result(replace(result, activity="Actions: 0 matched, 0 failed, 0 can't tell; Your rules: 0 "
                                               "recognised, 0 broken, 0 not recognised"))
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 6 and lines[2].startswith("Actions: ")


# --- the asks patterns moved to asks.json, unchanged

def test_the_head_patterns_read_from_asks_json_are_the_same_as_before():
    assert asks_mod._HEAD_REF.pattern == r'"head"\s*:\s*\{[^{}]*?"ref"\s*:\s*"([^"]{1,200})"'
    assert asks_mod._HEAD_FLAG.pattern == r"(?:--head[ =]|-f head=|--raw-field head=)['\"]?([^\s'\"]{1,200})"
