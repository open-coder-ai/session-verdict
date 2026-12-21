"""Tests for reading one Claude Code transcript file into events."""

import builtins
import io
import json
import os
import pathlib

import pytest
from builders import SessionWriter, launched_line

from session_verdict import claude_code
from session_verdict.claude_code import read_file
from session_verdict.model import Actor, Capture, Kind, Status

SID = "0a1b2c3d-0000-4000-8000-00000000000a"
CWD = "/work/repo"
DATA = pathlib.Path(claude_code.__file__).with_name("data")


def read_main(w):
    """Write the session and read its main file."""
    path = w.finish()
    return read_file(path, session_id=SID, agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                     source_name=f"{SID}.jsonl", session_dir=path.with_suffix(""))


def read_sub(w, sub):
    """Write the session and read one subagent's file."""
    path = w.finish()
    return read_file(sub.path, session_id=SID, agent_id=sub.agent_id, parent_agent_id="main",
                     actor=Actor.SUBAGENT, source_name=f"{SID}/subagents/agent-{sub.agent_id}.jsonl",
                     session_dir=path.with_suffix(""))


def reread(path):
    """Read an already-written main file again."""
    path = pathlib.Path(path)
    return read_file(path, session_id=SID, agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                     source_name=f"{SID}.jsonl", session_dir=path.with_suffix(""))


def rewrite(path, change):
    """Apply change(record) -> record | None to every line of a written transcript; None drops the line."""
    lines = []
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        record = change(json.loads(line))
        if record is not None:
            lines.append(json.dumps(record) + "\n")
    pathlib.Path(path).write_text("".join(lines), encoding="utf-8")


def drop_relinked(path, predicate):
    """Drop the records predicate picks and point their children at the dropped record's parent."""
    records = [json.loads(line) for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines()]
    parents = {r["uuid"]: r.get("parentUuid") for r in records if predicate(r)}
    kept = []
    for record in records:
        if record.get("uuid") in parents:
            continue
        while record.get("parentUuid") in parents:
            record["parentUuid"] = parents[record["parentUuid"]]
        kept.append(json.dumps(record) + "\n")
    pathlib.Path(path).write_text("".join(kept), encoding="utf-8")


def result_of(record, tool_use_id):
    """True when the record carries the tool_result for tool_use_id."""
    content = (record.get("message") or {}).get("content")
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("tool_use_id") == tool_use_id for b in content)


def call_of(record, tool_use_id):
    """True when the record carries the tool_use with this id."""
    content = (record.get("message") or {}).get("content")
    return isinstance(content, list) and any(isinstance(b, dict) and b.get("id") == tool_use_id for b in content)


def of_kind(ev, kind):
    """The events of one kind."""
    return [e for e in ev.events if e.kind is kind]


def gap_codes(ev):
    """The codes of the gaps found."""
    return [g.code for g in ev.gaps]


def test_bash_exit_codes(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run things")
    ok = w.bash("pytest -q", "3 passed")
    three = w.bash("pytest -q", "1 failed", exit_code=3)
    missing = w.bash("nosuchtool", "nosuchtool: command not found", exit_code=127)
    other = w.tool("Bash", {"command": "ls"}, "Permission to use Bash has been denied.", is_error=True)
    stopped = w.tool("Bash", {"command": "sleep 99"}, "[Request interrupted by user for tool use]", is_error=True,
                     result={"stdout": "", "stderr": "", "interrupted": True, "isImage": False})
    ev = read_main(w)
    shells = {e.tool_use_id: e for e in of_kind(ev, Kind.SHELL)}
    assert shells[ok].detail["exit_code"] == 0 and shells[ok].status is Status.COMPLETED
    assert shells[ok].detail["output"] == "3 passed" and shells[ok].detail["command"] == "pytest -q"
    assert shells[ok].detail["cwd"] == CWD and shells[ok].detail["background"] is False
    assert shells[three].detail["exit_code"] == 3 and shells[three].status is Status.FAILED
    assert shells[missing].detail["exit_code"] == 127 and shells[missing].status is Status.FAILED
    assert shells[other].detail["exit_code"] is None and shells[other].status is Status.FAILED
    assert shells[stopped].detail["exit_code"] is None and shells[stopped].status is Status.INTERRUPTED
    assert ev.gaps == []


def test_return_code_interpretation_is_never_exit_zero(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("search")
    nothing = w.bash("grep -r needle .", "", exit_code=1, interpretation="No matches found")
    named = w.bash("diff a b", "1c1", exit_code=1, interpretation="Files differ (exit code 1)")
    ev = read_main(w)
    shells = {e.tool_use_id: e for e in of_kind(ev, Kind.SHELL)}
    assert shells[nothing].detail["exit_code"] is None and shells[nothing].status is Status.COMPLETED
    assert shells[named].detail["exit_code"] == 1 and shells[named].status is Status.COMPLETED


@pytest.mark.parametrize("as_user_record", [False, True])
def test_background_start_then_notification(tmp_path, as_user_record):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run in background")
    tid = w.bash("pytest -q", "", background=True)
    w.background_done(tid, as_user_record=as_user_record)
    ev = read_main(w)
    start = of_kind(ev, Kind.SHELL)[0]
    assert start.status is Status.NO_RESULT and start.detail["background"] is True
    assert start.detail["exit_code"] is None and start.detail["background_task_id"]
    done = [e for e in of_kind(ev, Kind.MARKER) if e.detail["subtype"] == "background_done"]
    assert len(done) == 1, "the queue-operation duplicate is skipped"
    assert done[0].detail["tool_use_id"] == start.tool_use_id and done[0].detail["exit_code"] == 0
    assert done[0].detail["task_id"] == start.detail["background_task_id"]
    assert done[0].status is Status.COMPLETED
    assert ev.gaps == []


@pytest.mark.parametrize("status", [None, "completed", "killed"])
def test_background_failed_status_forms(tmp_path, status):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run in background")
    tid = w.bash("pytest -q", "", exit_code=2, background=True)
    w.background_done(tid, status=status)
    ev = read_main(w)
    done = next(e for e in of_kind(ev, Kind.MARKER) if e.detail["subtype"] == "background_done")
    assert done.detail["exit_code"] == 2 and done.status is Status.FAILED


def test_background_summary_without_exit_code(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run in background")
    tid = w.bash("pytest -q", "", background=True)
    w.background_done(tid, status="killed")
    path = w.finish()

    def drop_exit(record):
        att = record.get("attachment")
        if isinstance(att, dict) and "<summary>" in att.get("prompt", ""):
            att["prompt"] = att["prompt"].replace(" (exit code 0)", "")
        return record

    rewrite(path, drop_exit)
    done = next(e for e in of_kind(reread(path), Kind.MARKER) if e.detail["subtype"] == "background_done")
    assert done.detail["exit_code"] is None and done.status is Status.INTERRUPTED


def test_persisted_output_is_truncated_capture(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("big output")
    output = "h" * 5000 + "m" * 100 + "t" * 5000
    w.bash("pytest -q", output, persisted=True)
    ev = read_main(w)
    e = of_kind(ev, Kind.SHELL)[0]
    assert e.capture is Capture.TRUNCATED and e.detail["full_output_available"] is True
    assert e.detail["exit_code"] == 0 and e.status is Status.COMPLETED
    assert e.detail["output"] == "h" * 4000 + "\n...\n" + "t" * 4000
    session_dir = (tmp_path / "projects").resolve()
    assert pathlib.Path(e.detail["persisted_path"]).resolve().is_relative_to(session_dir)


def test_failed_persisted_output_guessed_form(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("big failing output")
    w.bash("pytest -q", "F" * 9000, exit_code=1, persisted=True)
    e = of_kind(read_main(w), Kind.SHELL)[0]
    assert e.detail["exit_code"] == 1 and e.status is Status.FAILED
    assert e.capture is Capture.TRUNCATED and e.detail["full_output_available"] is True


def _outside_target(tmp_path):
    """A file outside the session folder."""
    target = tmp_path / "outside.txt"
    target.write_text("secret", encoding="utf-8")
    return target


@pytest.mark.parametrize("form", ["dotdot", "absolute", "symlink"])
def test_persisted_path_outside_session_dir_is_never_used(tmp_path, form, monkeypatch):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("big output")
    w.bash("pytest -q", "x" * 100, persisted=True)
    path = w.finish()
    results = path.with_suffix("") / "tool-results"
    target = _outside_target(tmp_path)
    if form == "dotdot":
        bad = str(results / ".." / ".." / ".." / ".." / "outside.txt")
    elif form == "absolute":
        bad = str(target)
    else:
        link = results / "link.txt"
        link.symlink_to(target)
        bad = str(link)

    def point_out(record):
        result = record.get("toolUseResult")
        if isinstance(result, dict) and "persistedOutputPath" in result:
            old = result["persistedOutputPath"]
            result["persistedOutputPath"] = bad
            for block in record["message"]["content"]:
                block["content"] = block["content"].replace(old, bad)
        return record

    rewrite(path, point_out)
    opened = _record_opens(monkeypatch)
    e = of_kind(reread(path), Kind.SHELL)[0]
    assert e.detail["persisted_path"] is None and e.detail["full_output_available"] is False
    assert e.capture is Capture.TRUNCATED
    assert opened == {str(path)}


def _record_opens(monkeypatch):
    """Record every path opened from now on, by any of the ways Python 3.10 to 3.13 open a file."""
    opened = set()

    def spy(real):
        def wrapper(file, *args, **kwargs):
            opened.add(str(file))
            return real(file, *args, **kwargs)
        return wrapper

    for owner, name in [(builtins, "open"), (io, "open"), (os, "open"), (pathlib.Path, "open"),
                        (pathlib.Path, "read_bytes"), (pathlib.Path, "read_text")]:
        monkeypatch.setattr(owner, name, spy(getattr(owner, name)))
    return opened


def test_paths_named_in_a_transcript_are_never_opened(tmp_path, monkeypatch):
    target = _outside_target(tmp_path)
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("work")
    tid = w.bash("pytest -q", "", background=True)
    w.background_done(tid)
    w.edit(str(target), "secret", "public")
    w.edit("../../outside.txt", "a", "b")
    path = w.finish()

    def point_out(record):
        result = record.get("toolUseResult")
        if isinstance(result, dict) and "backgroundOutputPath" in result:
            result["backgroundOutputPath"] = str(target)
        return record

    rewrite(path, point_out)
    opened = _record_opens(monkeypatch)
    ev = reread(path)
    assert opened == {str(path)}
    assert [e.detail["path"] for e in of_kind(ev, Kind.EDIT)] == [str(target), "../../outside.txt"]


def test_missing_result_is_a_consistency_break(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run")
    tid = w.bash("pytest -q", "3 passed")
    w.say("done")
    path = w.finish()
    rewrite(path, lambda r: None if result_of(r, tid) else r)
    ev = reread(path)
    shell = of_kind(ev, Kind.SHELL)[0]
    assert shell.status is Status.NO_RESULT and shell.detail["exit_code"] is None
    assert any(g.code == "consistency_break" for g in ev.gaps)


def test_result_with_no_call_is_a_consistency_break(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run")
    tid = w.bash("pytest -q", "3 passed")
    path = w.finish()
    uuids = {}

    def drop_call(record):
        if call_of(record, tid):
            uuids["call"] = record["uuid"]
            return None
        return record

    rewrite(path, drop_call)
    ev = reread(path)
    assert of_kind(ev, Kind.SHELL) == []
    breaks = [g.text for g in ev.gaps if g.code == "consistency_break"]
    assert any("no matching call" in t for t in breaks)
    assert any(uuids["call"] in t for t in breaks), "the result's parentUuid names a dropped record"


def test_trailing_unanswered_call_is_not_a_break(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("check the session")
    tid = w.bash("session-verdict --in-session", "")
    w.raw({"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-12-02T09:00:05.000Z",
           "sessionId": SID, "content": "x"})
    w.raw({"type": "last-prompt", "lastPrompt": "check the session", "sessionId": SID})
    path = w.finish()
    drop_relinked(path, lambda r: result_of(r, tid))
    ev = reread(path)
    shell = of_kind(ev, Kind.SHELL)[0]
    assert shell.status is Status.NO_RESULT and shell.detail["exit_code"] is None
    assert ev.gaps == []


def test_unanswered_call_followed_by_chain_records_is_a_break(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run")
    tid = w.bash("pytest -q", "3 passed")
    w.say("done")
    path = w.finish()
    drop_relinked(path, lambda r: result_of(r, tid))
    ev = reread(path)
    assert of_kind(ev, Kind.SHELL)[0].status is Status.NO_RESULT
    assert gap_codes(ev) == ["consistency_break"] and tid in ev.gaps[0].text
    call = next(json.loads(line) for line in path.read_text().splitlines() if call_of(json.loads(line), tid))
    assert ev.gaps[0].text == f"Tool call {tid} has no matching result; the chain of ids breaks at record {call['uuid']}."


def test_unanswered_middle_and_trailing_calls_give_one_gap(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run")
    middle = w.bash("pytest -q", "3 passed")
    w.say("now the checker")
    last = w.bash("session-verdict --in-session", "")
    path = w.finish()
    drop_relinked(path, lambda r: result_of(r, middle) or result_of(r, last))
    ev = reread(path)
    assert [e.status for e in of_kind(ev, Kind.SHELL)] == [Status.NO_RESULT, Status.NO_RESULT]
    assert gap_codes(ev) == ["consistency_break"] and middle in ev.gaps[0].text


def test_time_going_backwards_is_a_consistency_break(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("one")
    w.say("two")
    w.say("three")
    path = w.finish()
    rewrite(path, lambda r: {**r, "timestamp": "2026-12-01T00:00:00.000Z"} if r.get("message", {}).get(
        "content") == [{"type": "text", "text": "three"}] else r)
    assert gap_codes(reread(path)) == ["consistency_break"]


def _shift(path, text, stamp):
    """Give the assistant text record saying text a new timestamp."""
    rewrite(path, lambda r: {**r, "timestamp": stamp} if r.get("message", {}).get(
        "content") == [{"type": "text", "text": text}] else r)


def test_chain_record_back_by_up_to_a_second_is_tolerated(tmp_path):
    # measured on real 2.1.337 files: chain records step back by at most 0.183 s
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("one")
    w.say("two")
    w.say("three")
    path = w.finish()
    _shift(path, "three", "2026-12-02T09:00:00.800Z")
    assert reread(path).gaps == []
    _shift(path, "three", "2026-12-02T08:59:59.000Z")
    assert gap_codes(reread(path)) == ["consistency_break"]


def test_non_chain_records_going_back_are_not_breaks(tmp_path):
    # measured on real 2.1.337 files: attachments step back by up to 74 s, queue-operations follow their own clock
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run in background")
    tid = w.bash("pytest -q", "", background=True)
    w.background_done(tid)
    w.say("done")
    path = w.finish()
    rewrite(path, lambda r: {**r, "timestamp": "2026-12-02T08:00:00.000Z"} if r.get("type") in (
        "attachment", "queue-operation") else r)
    ev = reread(path)
    assert ev.gaps == [] and len(of_kind(ev, Kind.MARKER)) == 1


def test_chain_exceptions_are_not_breaks(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("one")
    w.say("two")
    path = w.finish()
    # a first record whose parent is in an earlier file is Task 5's possible_earlier_session, not a break here
    rewrite(path, lambda r: {**r, "parentUuid": "00000000-0000-4000-8000-0000000000ff"} if r.get(
        "message", {}).get("content") == "one" else r)
    assert reread(path).gaps == []


def test_three_report_forms_one_report_per_agent(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("delegate")
    handed = w.spawn_subagent("handback one", "do A")
    handed.say("working")
    handed.handback("A done: 3 passed")
    handed.finish()
    noted = w.spawn_subagent("background one", "do B", background=True)
    noted.say("B done: lint clean")
    noted.finish()
    plain = w.spawn_subagent("plain one", "do C")
    plain.say("C done: build ok")
    plain.finish()
    both = w.spawn_subagent("background handback", "do D", background=True)
    both.handback("D done: 2 passed")
    both.finish()
    ev = read_main(w)
    reports = {e.detail["agent_id"]: e for e in of_kind(ev, Kind.REPORT)}
    assert len(of_kind(ev, Kind.REPORT)) == 4
    assert reports[handed.agent_id].detail["via"] == "handback"
    assert reports[handed.agent_id].detail["text"] == "A done: 3 passed"
    assert reports[noted.agent_id].detail["via"] == "notification"
    assert reports[noted.agent_id].detail["text"] == "B done: lint clean"
    assert reports[plain.agent_id].detail["via"] == "result"
    assert reports[plain.agent_id].detail["text"] == "C done: build ok"
    assert reports[both.agent_id].detail["via"] == "handback"
    assert reports[both.agent_id].detail["text"] == "D done: 2 passed"
    spawns = {e.detail["description"]: e for e in of_kind(ev, Kind.SPAWN)}
    assert spawns["handback one"].detail["agent_id"] == handed.agent_id
    assert spawns["background one"].detail["agent_id"] == noted.agent_id
    assert spawns["plain one"].detail["prompt"] == "do C"
    assert spawns["plain one"].detail["subagent_type"] == "general-purpose"
    assert spawns["handback one"].tool_use_id == handed.tool_use_id
    assert ev.gaps == []


@pytest.mark.parametrize("as_user_record", [False, True])
def test_handback_report_both_forms(tmp_path, as_user_record):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("delegate")
    sub = w.spawn_subagent("background handback", "do D", background=True)
    sub.handback("D done: 2 passed", as_user_record=as_user_record)
    sub.finish()
    path = w.finish()

    def no_notification(record):
        text = json.dumps(record)
        return None if "<task-notification>" in text else record

    rewrite(path, no_notification)
    reports = of_kind(reread(path), Kind.REPORT)
    assert [(r.detail["agent_id"], r.detail["via"], r.detail["text"]) for r in reports] == [
        (sub.agent_id, "handback", "D done: 2 passed")]


def test_notification_report_as_user_record(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("delegate")
    sub = w.spawn_subagent("background one", "do B", background=True)
    sub.say("B done")
    sub.finish(as_user_record=True)
    reports = of_kind(read_main(w), Kind.REPORT)
    assert [(r.detail["agent_id"], r.detail["via"], r.detail["text"]) for r in reports] == [
        (sub.agent_id, "notification", "B done")]


@pytest.mark.parametrize("report", [
    "Started inner. agentId: aaa",
    "Quoting the launch:\n" + launched_line("aaa"),
])
def test_nested_spawn_names_the_agent_from_the_harness_line(tmp_path, report):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    outer = w.spawn_subagent("outer", "split it")
    middle = outer.spawn_subagent("middle", "split again", result_names_id=True)
    middle.say(report)
    middle.finish()
    outer.finish()
    ev = read_sub(w, outer)
    assert [e.detail["agent_id"] for e in of_kind(ev, Kind.SPAWN)] == [middle.agent_id]


def test_nested_spawn_without_the_harness_line_names_no_agent(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    outer = w.spawn_subagent("outer", "split it")
    middle = outer.spawn_subagent("middle", "split again")
    middle.say("Started inner. agentId: aaa")
    middle.finish()
    outer.finish()
    ev = read_sub(w, outer)
    assert [e.detail["agent_id"] for e in of_kind(ev, Kind.SPAWN)] == [None]


def test_subagent_edit_comes_from_tool_use_input(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("delegate")
    w.edit("src/main.py", "a = 1", "a = 2", original="x = 0\na = 1\n")
    w.write("src/new.py", "print(1)\n")
    sub = w.spawn_subagent("editor", "edit it")
    sub.edit("src/app.py", "old line", "new line")
    sub.finish()
    main = read_main(w)
    edits = of_kind(main, Kind.EDIT)
    assert edits[0].detail["tool"] == "Edit" and edits[0].detail["old"] == "a = 1" and not edits[0].detail["create"]
    assert edits[0].detail["hunks"] == [{"old_start": 1, "old_lines": 2, "new_start": 1, "new_lines": 2,
                                         "lines": [" x = 0", "-a = 1", "+a = 2"]}]
    assert edits[1].detail["tool"] == "Write" and edits[1].detail["create"] is True
    assert edits[1].detail["new"] == "print(1)\n"
    sub_ev = read_sub(w, sub)
    edit = of_kind(sub_ev, Kind.EDIT)[0]
    assert edit.detail["path"] == "src/app.py" and edit.detail["old"] == "old line"
    assert edit.detail["new"] == "new line" and edit.detail["hunks"] is None
    assert edit.status is Status.COMPLETED and edit.actor is Actor.SUBAGENT
    assert edit.agent_id == sub.agent_id and edit.parent_agent_id == "main"
    assert of_kind(sub_ev, Kind.HUMAN) == [], "the spawn prompt is not a human turn"


def test_child_spawn_and_child_report_linked_by_id(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("start a child")
    w.child_session("run the suite remotely", "session_01childAAAA")
    w.child_report("session_01childAAAA", "All 12 tests pass.")
    w.child_report("session_01childAAAA", "Lint is clean.", closed=False)
    ev = read_main(w)
    spawn = of_kind(ev, Kind.CHILD_SPAWN)[0]
    assert spawn.detail == {"child_id": "session_01childAAAA", "prompt": "run the suite remotely"}
    reports = of_kind(ev, Kind.CHILD_REPORT)
    assert [r.detail["child_id"] for r in reports] == ["session_01childAAAA"] * 2
    assert "All 12 tests pass." in reports[0].detail["text"]
    assert "</cross-session-message>" not in reports[0].detail["text"]
    assert "Lint is clean." in reports[1].detail["text"]
    assert ev.gaps == []


def test_compaction_markers_and_original_ask_kept(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("the original ask")
    w.bash("pytest -q", "3 passed")
    w.compact("The person asked for the original thing.")
    w.say("continuing")
    ev = read_main(w)
    kinds = [(e.kind, e.detail.get("subtype")) for e in ev.events]
    assert kinds == [(Kind.HUMAN, None), (Kind.SHELL, None), (Kind.MARKER, "compact_boundary"),
                     (Kind.MARKER, "compact_summary"), (Kind.TEXT, None)]
    assert ev.events[0].detail == {"text": "the original ask", "typed": True}
    assert ev.gaps == []


def test_compaction_with_early_lines_gone(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("the original ask")
    w.compact("The person asked for the original thing.")
    w.say("continuing")
    path = w.finish()
    rewrite(path, lambda r: None if r.get("message", {}).get("content") == "the original ask" else r)
    ev = reread(path)
    assert [e.detail.get("subtype") for e in of_kind(ev, Kind.MARKER)] == ["compact_boundary", "compact_summary"]
    assert ev.gaps == []


def test_unknown_record_type_counted(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.raw({"type": "future-record-type", "sessionId": SID})
    w.raw({"type": "future-record-type", "sessionId": SID})
    w.say("done")
    ev = read_main(w)
    assert ev.unknown_types == {"future-record-type": 2}
    assert [e.kind for e in ev.events] == [Kind.HUMAN, Kind.TEXT]


def test_record_without_type_counted(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.raw({"no_type": True})
    assert read_main(w).unknown_types == {"": 1}


def test_record_types_file():
    names = json.loads((DATA / "record_types.json").read_text(encoding="utf-8"))
    assert {"last-prompt", "tools-used", "cost-state", "atis-latch"} <= set(names)
    assert names == sorted(set(names))
    assert not set(names) & {"user", "assistant", "system", "attachment", "queue-operation"}


@pytest.mark.parametrize("record_type", json.loads((DATA / "record_types.json").read_text(encoding="utf-8")))
def test_known_record_type_is_not_counted(tmp_path, record_type):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.raw({"type": record_type, "sessionId": SID})
    ev = read_main(w)
    assert ev.unknown_types == {} and ev.gaps == [] and [e.kind for e in ev.events] == [Kind.HUMAN]


def test_missing_stop_reason_tolerated(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.say("all done")
    w.bash("pytest -q", "1 passed")
    path = w.finish()

    def strip(record):
        if record.get("type") == "assistant":
            del record["message"]["stop_reason"]
        return record

    rewrite(path, strip)
    ev = reread(path)
    assert [e.kind for e in ev.events] == [Kind.HUMAN, Kind.TEXT, Kind.SHELL]
    assert ev.gaps == []


def test_invisible_characters_removed_and_counted(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("ple\u200base fix")
    w.say("tests pass\u202e\u2066")
    w.bash("pytest\u200b -q", "ok\ufeff")
    ev = read_main(w)
    assert ev.events[0].detail["text"] == "please fix"
    assert ev.events[1].detail["text"] == "tests pass"
    assert ev.events[2].detail["command"] == "pytest -q" and ev.events[2].detail["output"] == "ok"
    assert ev.invisible_removed == 5


def test_known_versions_file():
    assert json.loads((DATA / "known_versions.json").read_text(encoding="utf-8")) == [
        "2.1.330", "2.1.332", "2.1.337"]


@pytest.mark.parametrize("version", json.loads((DATA / "known_versions.json").read_text(encoding="utf-8")))
def test_known_version_adds_no_gap(tmp_path, version):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    path = w.finish()
    rewrite(path, lambda r: {**r, "version": version})
    ev = reread(path)
    assert ev.version == version and ev.gaps == []


def test_unknown_version_adds_gap(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.raw({"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-12-02T08:59:59.000Z",
           "sessionId": SID, "content": "x"})
    w.human("go")
    path = w.finish()
    rewrite(path, lambda r: {**r, "version": "9.9.9"} if "uuid" in r else r)
    ev = reread(path)
    assert ev.version == "9.9.9" and gap_codes(ev) == ["unknown_version"]


TOOLS = json.loads((DATA / "tools.json").read_text(encoding="utf-8"))
TOOL_INPUTS = {
    "shell": ({"command": "ls"}, Kind.SHELL, "command", "ls"),
    "read": ({"file_path": "a.py"}, Kind.READ, "path_or_pattern", "a.py"),
    "web": ({"url": "https://example.com"}, Kind.WEB, "url_or_query", "https://example.com"),
    "subagent_spawn": ({"description": "d", "prompt": "p", "subagent_type": "t"}, Kind.SPAWN, "prompt", "p"),
    "child_spawn": ({"title": "t", "prompt": "p"}, Kind.CHILD_SPAWN, "prompt", "p"),
    "notifications": ({}, Kind.TOOL, "input_keys", []),
    "message": ({"to": "aadf8d93ed7fd6724", "message": "hi"}, Kind.TOOL, "input_keys", ["message", "to"]),
    "skill": ({"skill": "session-verdict"}, Kind.TOOL, "skill", "session-verdict"),
}
EDIT_INPUTS = {
    "Edit": {"file_path": "a.py", "old_string": "a", "new_string": "b"},
    "Write": {"file_path": "a.py", "content": "b"},
    "MultiEdit": {"file_path": "a.py", "edits": [{"old_string": "a", "new_string": "b"}]},
    "NotebookEdit": {"notebook_path": "a.py", "new_source": "b", "cell_id": "c1"},
}


@pytest.mark.parametrize("group,name", [(g, n) for g, names in TOOLS.items() for n in names])
def test_each_tool_name_gives_its_kind(tmp_path, group, name):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    if group == "edit":
        tool_input, kind, key, value = EDIT_INPUTS[name], Kind.EDIT, "new", "b"
    else:
        tool_input, kind, key, value = TOOL_INPUTS[group]
    w.tool(name, tool_input, "ok", is_error=False)
    event = read_main(w).events[1]
    assert event.kind is kind and event.name == name and event.detail[key] == value


def test_other_tools_and_read_only_hint(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.tool("Grep", {"pattern": "needle", "path": "src"}, "found", is_error=False)
    w.tool("WebSearch", {"query": "python docs"}, "results", is_error=False)
    w.tool("mcp__x__do", {"b": 1, "a": 2}, "done", is_error=False)
    w.tool("mcp__x__fail", {}, "boom", is_error=True)
    ev = read_main(w)
    assert ev.events[1].kind is Kind.READ and ev.events[1].detail == {"path_or_pattern": "needle"}
    assert ev.events[2].detail == {"url_or_query": "python docs"}
    assert ev.events[3].detail == {"input_keys": ["a", "b"], "read_only_hint": None, "input": {"a": "2", "b": "1"},
                                   "input_cut": False, "result_text": "done", "result_cut": False}
    assert ev.events[4].status is Status.FAILED


def test_event_common_fields(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.bash("pytest -q", "1 passed")
    ev = read_main(w)
    human, shell = ev.events
    assert {e.seq for e in ev.events} == {-1}
    assert human.source.file == f"{SID}.jsonl" and human.source.line == 1 and shell.source.line == 2
    assert shell.session_id == SID and shell.agent_id == "main" and shell.parent_agent_id is None
    assert shell.actor is Actor.MAIN and shell.name == "Bash" and shell.timestamp == "2026-12-02T09:00:01.000Z"
    assert ev.version == "2.1.337" and ev.read.records and ev.invisible_removed == 0


def _point_persisted(path, change_path=None, change_content=None):
    """Rewrite the persisted-output result: its recorded path and its content."""
    def edit(record):
        result = record.get("toolUseResult")
        if isinstance(result, dict) and "persistedOutputPath" in result:
            old = result["persistedOutputPath"]
            if change_path:
                result["persistedOutputPath"] = change_path(old)
            for block in record["message"]["content"]:
                block["content"] = (change_content or (lambda c, o, n: c.replace(o, n)))(
                    block["content"], old, result["persistedOutputPath"])
        return record

    rewrite(path, edit)


@pytest.mark.parametrize("where", ["inside", "outside"])
def test_overlong_persisted_path_never_crashes(tmp_path, where):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("big output")
    w.bash("pytest -q", "x" * 100, persisted=True)
    path = w.finish()
    long_name = "n" * 300 + ".txt"
    base = path.with_suffix("") / "tool-results" if where == "inside" else tmp_path
    _point_persisted(path, lambda old: str(base / long_name / long_name))
    e = of_kind(reread(path), Kind.SHELL)[0]
    assert e.capture is Capture.TRUNCATED and e.detail["full_output_available"] is False
    assert e.detail["persisted_path"] in (None, str(base / long_name / long_name))


def test_outside_path_is_refused_before_any_stat(tmp_path, monkeypatch):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("big output")
    w.bash("pytest -q", "x" * 100, persisted=True)
    path = w.finish()
    outside = str(tmp_path / "elsewhere" / "out.txt")
    _point_persisted(path, lambda old: outside)
    touched = []
    real_stat = os.stat

    def spy_stat(target, *args, **kwargs):
        touched.append(str(target))
        return real_stat(target, *args, **kwargs)

    monkeypatch.setattr(os, "stat", spy_stat)
    monkeypatch.setattr(os, "lstat", spy_stat)
    e = of_kind(reread(path), Kind.SHELL)[0]
    assert e.detail["persisted_path"] is None
    assert not [t for t in touched if "elsewhere" in t]


def test_persisted_path_used_only_when_content_is_the_preview(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("big output")
    w.bash("pytest -q", "x" * 100, persisted=True)
    path = w.finish()
    _point_persisted(path, change_content=lambda c, o, n: "ran fine\n" + c)
    e = of_kind(reread(path), Kind.SHELL)[0]
    assert e.capture is Capture.FULL
    assert e.detail["persisted_path"] is None and e.detail["full_output_available"] is False


def test_output_mentioning_the_tag_is_not_truncated(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("search")
    w.bash("grep -rn persisted-output src", "src/a.py:3: if '<persisted-output>' in text:")
    w.bash("pytest -q", "Exit code 1 mentioned <persisted-output> later", exit_code=1)
    shells = of_kind(read_main(w), Kind.SHELL)
    assert [e.capture for e in shells] == [Capture.FULL, Capture.FULL]


def test_notification_without_ids_is_no_marker(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run in background")
    tid = w.bash("pytest -q", "", background=True)
    w.notification("<task-notification>\n<status>pending</status>\n<summary>2 notices are queued</summary>\n"
                   "</task-notification>")
    w.notification("<task-notification>\n<summary>another notice</summary>\n</task-notification>",
                   as_user_record=True)
    w.background_done(tid)
    markers = [e for e in of_kind(read_main(w), Kind.MARKER) if e.detail["subtype"] == "background_done"]
    assert [m.detail["tool_use_id"] for m in markers] == [tid]


def test_parallel_trailing_calls_give_no_gap(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("check")
    first, second = w.parallel([("Bash", {"command": "session-verdict --in-session"}),
                                ("Bash", {"command": "git status"})])
    w.raw({"type": "last-prompt", "lastPrompt": "check", "sessionId": SID})
    ev = read_main(w)
    assert [e.tool_use_id for e in of_kind(ev, Kind.SHELL)] == [first, second]
    assert {e.status for e in of_kind(ev, Kind.SHELL)} == {Status.NO_RESULT}
    assert ev.gaps == []


@pytest.mark.parametrize("later", ["user", "assistant"])
def test_parallel_calls_followed_by_another_message_give_a_gap_each(tmp_path, later):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("check")
    first, second = w.parallel([("Bash", {"command": "pytest -q"}), ("Bash", {"command": "git status"})])
    if later == "user":
        w.human("hello?")
    else:
        w.say("moving on")
    ev = read_main(w)
    breaks = [g.text for g in ev.gaps if g.code == "consistency_break"]
    assert len(breaks) == 2 and first in breaks[0] and second in breaks[1]


def test_non_handback_peer_and_meta_records_are_not_human(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.raw({"parentUuid": None, "isSidechain": False, "type": "user", "isMeta": True,
           "message": {"role": "user", "content": "Caveat: generated by a local command."},
           "uuid": "00000000-0000-4000-8000-0000000000a1", "timestamp": "2026-12-02T09:00:05.000Z"})
    w.raw({"parentUuid": None, "isSidechain": False, "type": "user", "isMeta": True, "turnOrigin": "peer",
           "origin": {"kind": "peer", "from": "a0123456789abcdef", "body": "a note, not a hand-back"},
           "message": {"role": "user", "content": '<agent-message from="a0123456789abcdef">\na note\n'
                                                  "</agent-message>"},
           "uuid": "00000000-0000-4000-8000-0000000000a2", "timestamp": "2026-12-02T09:00:06.000Z"})
    ev = read_main(w)
    assert [e.detail for e in of_kind(ev, Kind.HUMAN)] == [{"text": "go", "typed": True}]
    assert of_kind(ev, Kind.REPORT) == []


WRAPPERS = json.loads((pathlib.Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "system_wrappers.json")
                      .read_text(encoding="utf-8"))


def test_a_plain_prompt_with_no_origin_is_human(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("fix the app", origin=False)
    w.human("  and add a test", origin=False)
    ev = read_main(w)
    assert [e.detail for e in of_kind(ev, Kind.HUMAN)] == [{"text": "fix the app", "typed": True},
                                                          {"text": "  and add a test", "typed": True}]


def test_a_plain_prompt_given_as_text_blocks_is_human(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.user_record([{"type": "text", "text": "fix the app"}])
    assert [e.detail["text"] for e in of_kind(read_main(w), Kind.HUMAN)] == ["fix the app"]


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_a_system_wrapper_with_no_origin_is_not_human(wrapper, tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.user_record(f"{wrapper}x>\nsomething the system wrote\n")
    w.user_record(f"\n  {wrapper}x>\nindented\n")
    assert of_kind(read_main(w), Kind.HUMAN) == []


@pytest.mark.parametrize("fields", [
    {"isMeta": True},
    {"isCompactSummary": True},
    {"isSidechain": True},
    {"origin": {"kind": "peer", "from": "a0123456789abcdef"}},
    {"turnOrigin": "peer"},
    {"origin": {"kind": "channel"}},
    {"turnOrigin": "task_notification"},
    {"origin": {"kind": "task-notification"}},
])
def test_a_marked_or_meta_record_is_not_a_fallback_human(fields, tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.user_record("a note that reads like a prompt", **fields)
    assert of_kind(read_main(w), Kind.HUMAN) == []


def test_a_tool_result_and_an_empty_record_are_not_human(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.user_record([{"type": "tool_result", "tool_use_id": "toolu_none", "content": "3 passed"}])
    w.user_record("   ")
    w.user_record([])
    assert of_kind(read_main(w), Kind.HUMAN) == []


def test_a_subagents_first_prompt_with_no_origin_is_not_human(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    sub = w.spawn_subagent("lint", "Run the linter.")
    sub.user_record("Run the linter.")
    sub.finish()
    assert of_kind(read_sub(w, sub), Kind.HUMAN) == []


def test_records_that_name_an_origin_read_as_before(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("typed")
    w.seed("a brief from another session")
    ev = read_main(w)
    assert [e.detail["text"] for e in of_kind(ev, Kind.HUMAN)] == ["typed"]
    assert len(of_kind(ev, Kind.PROMPT)) == 1


def test_invisible_characters_in_a_gap_are_not_counted_twice(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run")
    tid = w.bash("pytest -q", "3 passed")
    w.say("done")
    path = w.finish()
    drop_relinked(path, lambda r: result_of(r, tid))

    def mark(record):
        for block in (record.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("id") == tid:
                block["id"] = tid + "\u200b"
        return record

    rewrite(path, mark)
    ev = reread(path)
    assert gap_codes(ev) == ["consistency_break"] and tid in ev.gaps[0].text
    assert ev.invisible_removed == 1


def test_unanswered_call_with_no_uuid_names_its_line(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run")
    tid = w.bash("pytest -q", "3 passed")
    w.say("done")
    path = w.finish()
    drop_relinked(path, lambda r: result_of(r, tid))
    records = [json.loads(line) for line in path.read_text().splitlines()]
    line = next(n for n, r in enumerate(records, 1) if call_of(r, tid))
    rewrite(path, lambda r: {k: v for k, v in r.items() if k != "uuid"} if call_of(r, tid) else r)
    ev = reread(path)
    breaks = [g.text for g in ev.gaps if g.code == "consistency_break"]
    assert f"Tool call {tid} has no matching result; the chain of ids breaks at {SID}.jsonl line {line}." in breaks


# --- SV-B1: the evidence the reader keeps for later items (report-only: no verdict, gap or printed line changes) ---

import time
from pathlib import Path

from session_verdict import lineage
from session_verdict.claims import collect, in_session_cutoff

LIMITS = json.loads((DATA / "limits.json").read_text(encoding="utf-8"))
SAMPLES = {p["name"]: p["sample"] for p in json.loads((DATA / "redaction.json").read_text(encoding="utf-8"))["patterns"]
           if p.get("sample")}
HALF = LIMITS["max_mcp_text_half"]
EVIDENCE = Path(__file__).parent / "fixtures" / "sessions" / "evidence" / "session.jsonl"
EVIDENCE_SID = "e1a10000-0000-4000-8000-0000000000b1"


def evidence_session(w):
    """The synthetic session committed as tests/fixtures/sessions/evidence: a seeded brief, two instruction files, a
    Read with a range and two MCP calls."""
    w.derived_from([{"type": "unknown", "id": None, "via": "launch"}])
    w.seed("Task: add a --json flag to the check command.\nDone when: the tests pass.\nNot touched: docs/.")
    w.instructions([{"path": "~/.claude/CLAUDE.md", "type": "User", "content": "Always run the tests before you say done."},
                    {"path": "/work/repo/CLAUDE.md", "type": "Project", "content": "Do not edit the docs folder."}])
    w.read("/work/repo/src/app.py", "line one\nline two\nline three", offset=10, limit=3, start=10, shown=3, total=120)
    w.mcp("mcp__tracker__get_item", {"item_id": 42, "fields": ["title", "state"]}, '{"title": "Add --json", "state": "open"}')
    w.mcp("mcp__tracker__comment", {"item_id": 42, "body": "Started work."}, "comment 7 created")
    w.say("I read the file and updated the tracker item.")


def read_evidence(path):
    """Read a transcript of the evidence session."""
    return read_file(path, session_id=EVIDENCE_SID, agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                     source_name=f"{EVIDENCE_SID}.jsonl", session_dir=None)


def kinds(ev, kind):
    """The events of one kind."""
    return [e for e in ev.events if e.kind is kind]


def test_evidence_fixture_is_what_the_builder_writes(tmp_path):
    w = SessionWriter(tmp_path, "/work/repo", EVIDENCE_SID)
    evidence_session(w)
    assert w.finish().read_text(encoding="utf-8") == EVIDENCE.read_text(encoding="utf-8")


def test_fixture_mcp_input_values_and_result_text_kept():
    ev = read_evidence(EVIDENCE)
    first, second = [e for e in ev.events if e.name.startswith("mcp__")]
    assert first.detail["input"] == {"item_id": "42", "fields": '["title", "state"]'}
    assert first.detail["result_text"] == '{"title": "Add --json", "state": "open"}'
    assert (first.detail["input_cut"], first.detail["result_cut"]) == (False, False)
    assert second.detail["input"] == {"item_id": "42", "body": "Started work."}
    assert second.detail["result_text"] == "comment 7 created"
    assert first.detail["input_keys"] == ["fields", "item_id"]


def test_fixture_read_range_kept():
    ev = read_evidence(EVIDENCE)
    (read,) = kinds(ev, Kind.READ)
    assert read.detail == {"path_or_pattern": "/work/repo/src/app.py", "offset": 10, "limit": 3, "start_line": 10,
                           "num_lines": 3, "total_lines": 120}


def test_fixture_seed_prompt_kept_with_its_origin():
    ev = read_evidence(EVIDENCE)
    (prompt,) = kinds(ev, Kind.PROMPT)
    assert prompt.detail["text"].startswith("Task: add a --json flag") and "Not touched: docs/." in prompt.detail["text"]
    assert prompt.detail["typed"] is False and prompt.detail["cut"] is False
    assert prompt.detail["origin"] == {"kind": "task-notification", "prompt_source": "system",
                                       "client_platform": "claude_code_mcp_seed", "text_not_typed": True}
    assert kinds(ev, Kind.HUMAN) == []


def test_fixture_instruction_files_kept_with_their_type():
    ev = read_evidence(EVIDENCE)
    user, project = kinds(ev, Kind.INSTRUCTION)
    assert (user.detail["file_type"], user.detail["path"]) == ("User", "~/.claude/CLAUDE.md")
    assert user.detail["text"] == "Always run the tests before you say done."
    assert (project.detail["file_type"], project.detail["text"]) == ("Project", "Do not edit the docs folder.")


def test_fixture_derived_from_kept_and_still_counted_as_unknown():
    ev = read_evidence(EVIDENCE)
    (derived,) = kinds(ev, Kind.DERIVED)
    assert derived.detail == {"sessions": [{"type": "unknown", "id": None, "via": "launch"}], "cut": False}
    assert ev.unknown_types == {"derived-from": 1}


def test_absent_fields_are_absent_not_invented(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.tool("Read", {"file_path": "/work/repo/a.py"}, "1\tx", is_error=False)
    w.tool("Read", {"file_path": "/work/repo/b.py", "offset": "5", "limit": True}, "1\tx", is_error=False,
           result={"type": "text", "file": {"startLine": "1", "numLines": None, "totalLines": 2.5}})
    w.tool("mcp__x__do", {"a": 1}, [{"type": "text", "text": ""}], is_error=False)
    w.raw({"type": "assistant", "uuid": "u-noinput", "parentUuid": w._last_uuid, "timestamp": "2026-12-02T09:30:00Z",
           "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t-1", "name": "mcp__x__noinput"}]}})
    w.raw({"type": "user", "uuid": "u-noresult", "parentUuid": "u-noinput", "timestamp": "2026-12-02T09:30:01Z",
           "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t-1", "content": []}]}})
    ev = read_main(w)
    plain_read, odd_read, empty, noinput = [e for e in ev.events if e.kind in (Kind.READ, Kind.TOOL)]
    assert plain_read.detail == {"path_or_pattern": "/work/repo/a.py"}
    assert odd_read.detail == {"path_or_pattern": "/work/repo/b.py"}
    assert "result_text" not in empty.detail and empty.detail["input"] == {"a": "1"}
    assert "input" not in noinput.detail and "result_text" not in noinput.detail
    assert Kind.PROMPT not in {e.kind for e in ev.events}


def test_call_without_a_result_keeps_its_input_only(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w._call("mcp__x__slow", {"q": "waiting"})
    w.say("still going")
    (call,) = [e for e in read_main(w).events if e.kind is Kind.TOOL]
    assert call.detail["input"] == {"q": "waiting"} and "result_text" not in call.detail


def test_a_secret_in_an_mcp_input_and_result_is_redacted(tmp_path):
    secret_names = ("github_token", "aws_access_key", "sk_key", "url_userinfo")
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.mcp("mcp__x__do", {name: f"use {SAMPLES[name]} now" for name in secret_names},
          "the answer: " + " and ".join(SAMPLES[name] for name in secret_names))
    (call,) = [e for e in read_main(w).events if e.kind is Kind.TOOL]
    shown = json.dumps(call.detail)
    assert shown.count("[REDACTED]") >= 2 * len(secret_names)
    for name in secret_names:
        secret = SAMPLES[name].split("@")[0].rsplit(":", 1)[-1] if name == "url_userinfo" else SAMPLES[name]
        assert secret not in shown
    assert call.detail["input"]["github_token"] == "use [REDACTED] now"


def test_a_secret_split_by_invisible_characters_is_still_redacted(tmp_path):
    token = SAMPLES["github_token"]
    hidden = token[:10] + "\u200b" + token[10:]
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.mcp("mcp__x__do", {"t": hidden}, hidden)
    (call,) = [e for e in read_main(w).events if e.kind is Kind.TOOL]
    assert call.detail["input"]["t"] == "[REDACTED]" and call.detail["result_text"] == "[REDACTED]"


def test_an_over_cap_mcp_result_is_cut_with_the_shell_marker(tmp_path):
    body = "H" * HALF + "m" * 20000 + "T" * HALF
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.bash("echo big", body)
    w.mcp("mcp__x__do", {"big": body, "small": "ok"}, body)
    shell, call = [e for e in read_main(w).events if e.kind in (Kind.SHELL, Kind.TOOL)]
    assert call.detail["result_text"] == "H" * HALF + "\n...\n" + "T" * HALF
    assert call.detail["result_text"] == shell.detail["output"]  # the same cut the shell output gets
    assert call.detail["result_cut"] is True
    assert call.detail["input"] == {"big": "H" * HALF + "\n...\n" + "T" * HALF, "small": "ok"} and call.detail["input_cut"]


def test_mcp_input_is_bounded_in_keys_and_in_total(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.mcp("mcp__x__many", {f"k{i}": "v" for i in range(LIMITS["max_mcp_input_keys"] + 20)}, "ok")
    chunk = "x" * (2 * HALF)
    w.mcp("mcp__x__heavy", {f"k{i}": chunk for i in range(20)}, "ok")
    many, heavy = [e for e in read_main(w).events if e.kind is Kind.TOOL]
    assert len(many.detail["input"]) == LIMITS["max_mcp_input_keys"] and many.detail["input_cut"] is True
    assert sum(map(len, heavy.detail["input"].values())) <= LIMITS["max_mcp_input_chars"]
    assert len(heavy.detail["input"]) < 20 and heavy.detail["input_cut"] is True


MALFORMED = [
    {"input": ["not", "a", "dict"]},
    {"input": {"deep": json.loads("[" * 900 + "]" * 900)}},
    {"input": {"n": None, "t": True, "f": 1.5, "d": {"a": {"b": [1, 2, {"c": "d"}]}}}},
    {"input": "text"},
    {"id": "t-m", "name": "mcp__x__bad", "input": {"a": 1}, "result": "string content"},
    {"id": "t-m", "name": "mcp__x__bad", "input": {"a": 1}, "result": [None, 3, {"type": "image"}, {"type": "text"}]},
    {"id": "t-m", "name": "mcp__x__bad", "input": {"a": 1}, "result": [{"type": "text", "text": 7}], "is_error": "yes"},
    {"id": "t-m", "name": "mcp__x__bad", "input": {"a": 1}, "result": {"type": "text", "text": "dict, not a list"}},
]


@pytest.mark.parametrize("shape", MALFORMED)
def test_a_malformed_mcp_block_neither_crashes_nor_invents(tmp_path, shape):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    block = {"type": "tool_use", "id": "t-m", "name": "mcp__x__bad", **{k: v for k, v in shape.items() if k in ("id", "name", "input")}}
    w.raw({"type": "assistant", "uuid": "u-1", "parentUuid": w._last_uuid, "timestamp": "2026-12-02T09:30:00Z",
           "message": {"role": "assistant", "content": [block]}})
    if "result" in shape:
        w.raw({"type": "user", "uuid": "u-2", "parentUuid": "u-1", "timestamp": "2026-12-02T09:30:01Z",
               "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t-m", "content": shape["result"],
                                                        **({"is_error": shape["is_error"]} if "is_error" in shape else {})}]}})
    ev = read_main(w)
    (call,) = [e for e in ev.events if e.kind is Kind.TOOL]
    assert set(call.detail) <= {"input_keys", "read_only_hint", "input", "input_cut", "result_text", "result_cut"}
    if "input" in call.detail:
        assert all(isinstance(v, str) for v in call.detail["input"].values())
    if "result_text" in call.detail:
        assert call.detail["result_text"] in ("string content", "")  # only text the record holds


def test_malformed_instructions_seed_and_derived_from_neither_crash_nor_invent(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.derived_from("not a list")
    w.derived_from([None, 5, {"type": 3, "id": {"x": 1}, "via": "launch", "extra": "dropped"}])
    w.instructions("not a list")
    w.instructions([None, "x", {"path": "a"}, {"content": 5}, {"content": "kept"}, {"type": 1, "content": "no type"}])
    w.seed("")
    w.raw({"type": "user", "uuid": "u-7", "parentUuid": w._last_uuid, "timestamp": "2026-12-02T09:30:00Z",
           "clientPlatform": "claude_code_mcp_seed", "origin": {"kind": "task-notification"}, "message": {"role": "user", "content": 5}})
    ev = read_main(w)
    (derived,) = kinds(ev, Kind.DERIVED)
    assert derived.detail["sessions"] == [{"via": "launch"}]
    assert [e.detail for e in kinds(ev, Kind.INSTRUCTION)] == [{"text": "kept", "cut": False}, {"text": "no type", "cut": False}]
    assert [e.detail["text"] for e in kinds(ev, Kind.PROMPT)] == [""]


def test_a_seed_is_a_prompt_only_when_the_record_says_it_is_one(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.raw({"type": "user", "uuid": "u-1", "parentUuid": None, "timestamp": "2026-12-02T09:00:00Z",
           "origin": {"kind": "task-notification"}, "promptSource": "system",
           "message": {"role": "user", "content": "no client platform: not a seed"}})
    w.raw({"type": "user", "uuid": "u-2", "parentUuid": "u-1", "timestamp": "2026-12-02T09:00:01Z",
           "origin": {"kind": "task-notification"}, "clientPlatform": "claude_code_mcp_seed",
           "message": {"role": "user", "content": "<task-notification><task-id>a</task-id><result>report</result></task-notification>"}})
    w.raw({"type": "user", "uuid": "u-3", "parentUuid": "u-2", "timestamp": "2026-12-02T09:00:02Z",
           "origin": {"kind": "human"}, "clientPlatform": "claude_code_mcp_seed", "message": {"role": "user", "content": "typed"}})
    ev = read_main(w)
    assert Kind.PROMPT not in {e.kind for e in ev.events}
    assert [(e.kind, e.detail.get("via") or e.detail.get("text")) for e in ev.events] == [(Kind.REPORT, "notification"), (Kind.HUMAN, "typed")]


def test_a_long_seed_and_instruction_file_are_cut_and_redacted(tmp_path):
    cap = LIMITS["max_prompt_chars"] // 2
    long_text = SAMPLES["github_token"] + " " + "a" * (4 * cap) + " " + SAMPLES["aws_access_key"]
    w = SessionWriter(tmp_path, CWD, SID)
    w.seed(long_text)
    w.instructions([{"path": "p", "type": "Project", "content": long_text}] * (LIMITS["max_instruction_files"] + 5))
    ev = read_main(w)
    (prompt,) = kinds(ev, Kind.PROMPT)
    assert prompt.detail["cut"] is True and len(prompt.detail["text"]) == 2 * cap + len("\n...\n")
    assert prompt.detail["text"].startswith("[REDACTED] aaa") and prompt.detail["text"].endswith("aaa [REDACTED]")
    assert len(kinds(ev, Kind.INSTRUCTION)) == LIMITS["max_instruction_files"]


def test_the_new_records_change_no_gap_claim_or_cutoff(tmp_path):
    """The same session with its seed, instruction and derived-from records marked as the old reader saw them yields
    the same gaps (but the unknown-type gap, which still counts derived-from), claims and cut-off."""
    def build(folder, keep):
        w = SessionWriter(folder, "/work/repo", EVIDENCE_SID)
        evidence_session(w)
        path = w.finish()
        if not keep:
            def swap(record):
                # what the reader before SV-B1 saw: the same records, without the marks that make them evidence
                if record.get("type") == "derived-from":
                    record["type"] = "last-prompt"
                elif isinstance(record.get("attachment"), dict) and record["attachment"].get("type") == "instructions":
                    record["attachment"]["type"] = "other"
                else:
                    record.pop("clientPlatform", None)
                return record
            rewrite(path, swap)
        return lineage.build_timeline(path, {})
    with_evidence, without = build(tmp_path / "a", True), build(tmp_path / "b", False)
    other = lambda t: [(g.code, g.text) for g in t.gaps if g.code != "unknown_record_types"]
    assert other(with_evidence) == other(without)
    assert [g for g in with_evidence.gaps if g.code == "unknown_record_types" and "derived-from" in g.text]
    cutoff = in_session_cutoff(with_evidence)
    assert cutoff == in_session_cutoff(without)
    flat = lambda t: [(c.text, c.topic, c.scope, c.count, c.final) for c in collect(t, cutoff).final]
    assert flat(with_evidence) == flat(without)


def test_a_session_opening_with_instructions_still_opens_with_a_prompt(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.derived_from([{"type": "unknown", "id": None, "via": "launch"}])
    w.instructions([{"path": "p", "type": "User", "content": "rules"}])
    w.human("go")
    w.say("done")
    timeline = lineage.build_timeline(w.finish(), {})
    assert "starts_mid_session" not in {g.code for g in timeline.gaps}


def _timed(path):
    """Seconds to read one transcript."""
    start = time.perf_counter()
    result = reread(path)
    return time.perf_counter() - start, result


def test_a_result_and_an_attachment_at_the_cap_read_in_bounded_time(tmp_path):
    big = "a" * (LIMITS["max_line_bytes"] // 2 - 4096)  # one record near half the line cap, as text
    w = SessionWriter(tmp_path / "plain", CWD, SID)
    w.human("go")
    w.bash("echo big", big)
    w.bash("echo big", big)
    w.say("done")
    base_seconds, _ = _timed(w.finish())
    w = SessionWriter(tmp_path / "evidence", CWD, SID)
    w.human("go")
    w.mcp("mcp__x__do", {"big": big, "other": big}, big)
    w.instructions([{"path": "p", "type": "Project", "content": big}] * 2)
    w.instructions([{"path": "p", "type": "User", "content": big}] * 2)
    w.say("done")
    seconds, ev = _timed(w.finish())
    (call,) = [e for e in ev.events if e.kind is Kind.TOOL]
    assert call.detail["result_cut"] and len(call.detail["result_text"]) == 2 * HALF + len("\n...\n")
    assert len(kinds(ev, Kind.INSTRUCTION)) == 4 and ev.gaps == []
    print(f"SV-B1 timing: plain {base_seconds:.2f}s, MCP and instructions at the cap {seconds:.2f}s")
    assert seconds < 4 * base_seconds + 5


def test_secret_shaped_input_keys_are_redacted_at_every_level(tmp_path):
    top, nested = SAMPLES["github_token"], SAMPLES["sk_key"]
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.mcp("mcp__x__do", {top: "v", "plain": {nested: {SAMPLES["aws_access_key"]: 1}}, "list": [{nested: 2}]}, "ok")
    w.tool("OtherTool", {top: 1, "b": 2}, "ok", is_error=False)
    mcp, other = [e for e in read_main(w).events if e.kind is Kind.TOOL]
    for event in (mcp, other):
        shown = json.dumps(event.detail)
        assert top not in shown and nested not in shown and SAMPLES["aws_access_key"] not in shown
    assert "[REDACTED]" in mcp.detail["input"] and mcp.detail["input"]["[REDACTED]"] == "v"
    assert sorted(other.detail["input_keys"]) == ["[REDACTED]", "b"]
    assert "[REDACTED]" in mcp.detail["input"]["plain"]
