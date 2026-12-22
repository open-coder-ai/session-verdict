"""Tests for the session tree: the fan-out ledger, the spawn and message claims, and the counts on a child's gap line."""

from pathlib import Path

from builders import SessionWriter

from session_verdict.actions import build_facts, build_ledger, fan_out
from session_verdict.lineage import build_timeline
from session_verdict.model import Actor, Capture, Event, Kind, Level, Source, Status

FIXTURES = Path(__file__).parent / "fixtures" / "sessions"
SID = "0a1b2c3d-0000-4000-8000-00000000005a"
CHILD = "session_a1childCCCC"


def event(seq, kind, detail, name="", status=Status.COMPLETED, agent="main", tool_use_id=None):
    """One event at line seq of the main session."""
    actor = Actor.MAIN if agent == "main" else Actor.SUBAGENT
    return Event(seq, "2026-12-12T10:00:00Z", kind, "s", agent, None, actor, Source("s.jsonl", seq), status,
                 Capture.FULL, tool_use_id or f"t{seq}", name, detail)


def send(seq, given, status=Status.COMPLETED):
    """A built-in SendMessage call; given None is a record that did not keep the call's input."""
    detail = {"input_keys": sorted(given or {}), "read_only_hint": None}
    if given is not None:
        detail["input"] = given
    return event(seq, Kind.TOOL, detail, "SendMessage", status)


def mcp_send(seq, session_id, message):
    """An MCP send_message call to a remote session, with its input kept."""
    return event(seq, Kind.TOOL, {"input_keys": ["message", "session_id"], "read_only_hint": None,
                                  "input": {"session_id": session_id, "message": message}},
                 "mcp__claude-code-remote__send_message")


def create(seq, child, status=Status.COMPLETED):
    """A create_session call; child None is a result that names no id."""
    return event(seq, Kind.CHILD_SPAWN, {"child_id": child, "prompt": "lint it"}, "mcp__claude-code-remote__create_session",
                 status)


def text(seq, body):
    """A main-agent text event."""
    return event(seq, Kind.TEXT, {"text": body})


def ledger_of(*events, final=None):
    """The ledger of the events, with the final report the text events unless given."""
    texts = [e for e in events if e.kind is Kind.TEXT]
    return build_ledger(list(events), list(texts if final is None else final), [], [])


def test_sendmessage_makes_a_message_fact_with_its_target_and_text():
    facts, _, _ = build_facts([send(1, {"to": "aadf8d93ed7fd6724", "message": "fix the parser test"})])
    assert [(f.kind, f.ok, f.args) for f in facts] == [
        ("message", True, {"target": "aadf8d93ed7fd6724", "kept": True, "words": 4})]


def test_sendmessage_whose_input_was_not_kept_is_a_message_with_no_target():
    facts, _, _ = build_facts([send(1, None)])
    assert [(f.kind, f.args["target"], f.args["kept"]) for f in facts] == [("message", None, False)]


def test_a_failed_spawn_does_not_match_a_spawn_claim():
    failed = ledger_of(create(1, None, Status.FAILED), text(2, "I spawned a worker."))
    assert [r.level for r in failed.rows] == [Level.FAILED]
    worked = ledger_of(create(1, CHILD), text(2, "I spawned a worker."))
    assert [r.level for r in worked.rows] == [Level.IN_SESSION]


def test_a_message_claim_matches_only_a_kept_message():
    kept = ledger_of(send(1, {"to": "aadf8d93ed7fd6724", "message": "rerun the tests"}),
                     text(2, "I told the worker to rerun the tests."))
    assert [(r.level, r.evidence) for r in kept.rows] == [(Level.IN_SESSION, "message sent at line 1")]
    not_kept = ledger_of(send(1, None), text(2, "I told the worker to rerun the tests."))
    assert [(r.level, r.reason) for r in not_kept.rows] == [
        (Level.CANT_TELL, "the record did not keep what the message call sent")]


def test_fan_out_counts_messages_and_reports_for_a_remote_child():
    events = [create(1, CHILD), mcp_send(2, CHILD, "lint it again"), mcp_send(3, CHILD, "and report"),
              event(4, Kind.CHILD_REPORT, {"child_id": CHILD, "text": "Lint is clean."})]
    rows = fan_out(build_facts(events)[0], events)
    assert [(r.child, r.kind, r.spawned_line, r.spawned_ok, r.messages, r.reports, r.record_read) for r in rows] == [
        (CHILD, "session", 1, True, 2, 1, False)]


def test_a_session_with_no_children_has_no_ledger_rows():
    events = [text(1, "I read the file."), send(2, None)]
    assert fan_out(build_facts(events)[0], events) == []
    assert ledger_of(*events).children == ()


def test_fan_out_for_a_subagent_on_a_real_record_is_one_row_and_its_record_is_missing():
    timeline = build_timeline(FIXTURES / "00000000-0000-4000-8000-000000000004.jsonl", {})
    rows = fan_out(build_facts(timeline.events)[0], timeline.events)
    assert [(r.child, r.kind, r.spawned_line, r.spawned_ok, r.messages, r.reports, r.record_read) for r in rows] == [
        ("acdd22464e745bf4e", "subagent", 1, True, 0, 0, False)]


def test_the_child_gap_line_carries_the_messages_sent_and_the_reports_received(tmp_path):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("start a child")
    w.child_session("lint it remotely", CHILD)
    w.mcp("mcp__claude-code-remote__send_message", {"session_id": CHILD, "message": "lint it again"}, "sent")
    w.child_report(CHILD, "Lint is clean.")
    w.say("Done.")
    gaps = [g for g in build_timeline(w.finish(), {}).gaps if g.code == "child_unreachable"]
    assert len(gaps) == 1
    assert gaps[0].text.startswith('Linked session a1ch...: asked "lint it remotely", reported "Lint is clean."')
    assert gaps[0].text.endswith(", 1 message sent, 1 report received.")
    assert gaps[0].affects == ()


def test_a_sendmessage_input_is_kept_and_redacted_like_an_mcp_input(tmp_path):
    secret = "xoxb-" + "1234567890-abcdefABCDEF"
    message = f"use the token {secret} to push the branch"
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("message the worker")
    blocks = [{"type": "text", "text": "ok"}]
    w.tool("SendMessage", {"to": "aadf8d93ed7fd6724", "message": message}, blocks, result=blocks)
    w.mcp("mcp__claude-code-remote__send_message", {"session_id": CHILD, "message": message}, "sent")
    events = [e for e in build_timeline(w.finish(), {}).events if e.kind is Kind.TOOL]
    send_message, mcp = (e.detail["input"]["message"] for e in events if e.name in ("SendMessage",
                                                                                    "mcp__claude-code-remote__send_message"))
    assert send_message == mcp
    assert secret not in send_message and "[REDACTED]" in send_message
    assert "to" not in next(e for e in events if e.name == "mcp__claude-code-remote__send_message").detail["input"]


def test_child_rows_fail_closed_to_no_rows(monkeypatch):
    from session_verdict import actions

    def boom(events):
        raise RuntimeError("fault")

    monkeypatch.setattr(actions, "build_facts", boom)
    assert actions.child_rows([create(1, CHILD)]) == []
