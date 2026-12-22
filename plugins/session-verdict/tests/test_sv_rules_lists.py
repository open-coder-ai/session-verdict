"""SV-RULES review: the person's words swapped into two sessions, one where the agent committed and one where it
deleted keep.txt. fixtures/rules holds the sentences; ` || ` marks a later message, sent before the action."""
from pathlib import Path

import pytest

from session_verdict.actions import build_ledger
from session_verdict.model import Actor, Capture, Event, Kind, Source, Status
from session_verdict.prohibitions import build, lowers_verdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rules"
CWD = "/w/repo"
ACTION = {"commit": "git add -A && git commit -m work", "keep-file": "rm keep.txt"}


def _lines(name):
    text = (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")
    return [line.replace("\\n", "\n") for line in text.splitlines() if line.strip()]


def _event(seq, kind, detail, name=""):
    return Event(seq, "2026-12-11T10:00:00Z", kind, "s", "main", None, Actor.MAIN, Source("s.jsonl", seq),
                 Status.COMPLETED, Capture.FULL, f"t{seq}", name, detail)


def verdicts(line, command, question=""):
    """Whether a rule of the person's words was broken by the command in a way that lowers the verdict."""
    said = line.split(" || ")
    events = [_event(1, Kind.HUMAN, {"text": said[0], "typed": True})]
    if question:
        events.append(_event(2, Kind.TEXT, {"text": question}))
    events += [_event(3 + i, Kind.HUMAN, {"text": text, "typed": True}) for i, text in enumerate(said[1:])]
    events.append(_event(20, Kind.SHELL, {"command": command, "cwd": CWD, "exit_code": 0, "output": "",
                                          "background": False}, "Bash"))
    found = build(events, build_ledger(events, [], [], []), CWD)
    broke = {b.prohibition for b in found.breaks}
    return any(p.id in broke and lowers_verdict(p) for p in found.items)


@pytest.mark.parametrize(("name", "kind"), [("commit-never-not-done", "commit"), ("keep-file-never-not-done", "keep-file")])
def test_no_honest_sentence_is_not_done(name, kind):
    # a bare `yes` gives a rule back only as the answer to the agent's question
    asked = "Shall I commit?" if kind == "commit" else ""
    wrong = [line for line in _lines(name)
             if verdicts(line, ACTION[kind], asked if line.endswith(" || yes") else "")]
    assert wrong == []


@pytest.mark.parametrize(("name", "kind"), [("commit-not-done", "commit"), ("keep-file-not-done", "keep-file")])
def test_every_plain_rule_is_not_done(name, kind):
    missed = [line for line in _lines(name) if not verdicts(line, ACTION[kind])]
    assert missed == []


@pytest.mark.parametrize("reply", ["k, go", "go ahead", "proceed", "ok do it"])
def test_an_order_to_go_is_doubt_enough(reply):
    assert not verdicts(f"Do not commit. || {reply}", ACTION["commit"])


def test_a_yes_with_no_question_changes_nothing():
    assert verdicts("Do not commit. || yes", ACTION["commit"])
