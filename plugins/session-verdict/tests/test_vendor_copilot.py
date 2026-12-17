"""SV-R1f: the Copilot reader (vendors/copilot_events.py) reads an agent session's events.jsonl into the events the Claude Code
reader gives. The fixture is cut from a sanitized VS Code sample: session start, the prompt, the shell calls with their
recorded exit codes, a view, and the closing message. Other cases are written inline so each rule has its own file."""
import json
from pathlib import Path

import pytest

from session_verdict.model import Actor, Kind, Status
from session_verdict.vendors import copilot_events as copilot

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "copilot" / "events.jsonl"
SID = "00000000-0000-4000-8000-0000000000a1"
AT = "2026-12-13T15:00:00.000Z"
NO_RESULT_NOTE = copilot.NOTE_NO_RESULT
COMPOUND = "unknown — compound command"


def run(path):
    """The events of one events file, read as the main agent's."""
    return copilot.read(path, session_id=SID, agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                        source_name="events.jsonl")


def write(tmp_path, lines):
    """One events file holding the given lines, each a JSON text."""
    path = tmp_path / "events.jsonl"
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def event(kind, data, n=0):
    """One Copilot event line as the agent writes it."""
    return json.dumps({"type": kind, "data": data, "id": f"e{n}", "timestamp": AT, "parentId": None})


def session(cwd="D:\\work\\sample"):
    """A session.start line whose folder is cwd."""
    return event("session.start", {"context": {"cwd": cwd}})


def begin(tool_id, command, n=1):
    """A powershell tool.execution_start."""
    return event("tool.execution_start", {"toolCallId": tool_id, "toolName": "powershell",
                                          "arguments": {"command": command}}, n)


def finish(tool_id, exit_code, n=2, content=""):
    """A powershell tool.execution_complete with a shellExecution exit code."""
    return event("tool.execution_complete", {"toolCallId": tool_id, "success": True,
                                             "shellExecution": {"exitCode": exit_code},
                                             "result": {"content": content}}, n)


def calls(result):
    """The shell and read events by toolCallId."""
    return {e.tool_use_id: e for e in result.events if e.kind in (Kind.SHELL, Kind.READ)}


def test_recorded_exit_codes_are_kept_in_order():
    got = calls(run(FIXTURE))
    ids = ("call_0004", "call_0006", "call_0007", "call_0010")
    assert [got[t].detail["exit_code"] for t in ids] == [1, 3, 1, 0]
    assert [got[t].status for t in ids] == [Status.FAILED, Status.FAILED, Status.FAILED, Status.COMPLETED]
    assert all(got[t].detail["exit_evidence"] == "numeric" for t in ids)


def test_write_output_call_is_unknown_as_a_compound_command():
    event_ = calls(run(FIXTURE))["call_0005"]
    assert event_.detail["exit_code"] is None
    assert event_.detail["exit_note"] == COMPOUND
    assert event_.detail["exit_evidence"] == "none"
    assert event_.status is Status.NO_RESULT


def test_guarded_commit_keeps_its_recorded_zero():
    event_ = calls(run(FIXTURE))["call_0011"]
    assert event_.detail["exit_code"] == 0
    assert event_.detail["exit_note"] is None
    assert event_.detail["exit_evidence"] == "numeric"
    assert event_.status is Status.COMPLETED


def test_view_is_a_read_with_its_path():
    event_ = calls(run(FIXTURE))["call_0008"]
    assert event_.kind is Kind.READ
    assert event_.detail["path_or_pattern"] == "C:\\sample\\calc.py"
    assert event_.status is Status.COMPLETED


def test_cwd_comes_from_session_start():
    shells = [e for e in run(FIXTURE).events if e.kind is Kind.SHELL]
    assert shells and all(e.detail["cwd"] == "C:\\sample" for e in shells)


def test_fixture_reads_the_prompt_and_the_closing_message():
    result = run(FIXTURE)
    first, last = result.events[0], result.events[-1]
    assert first.kind is Kind.HUMAN and first.detail["typed"] is True
    assert last.kind is Kind.TEXT and last.detail["text"].startswith("The tests pass.")
    # the only gap is the two PowerShell-syntax calls (Write-Output with $LASTEXITCODE; Get-Content | Set-Content)
    assert [g.code for g in result.gaps] == [copilot.POWERSHELL]
    assert "(lines 6, 14)" in result.gaps[0].text


@pytest.mark.parametrize("command, note", [
    ("git add -A; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; git commit -m x", None),
    ("a; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; b; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; c", None),
    ("a; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; b", None),
    ("run-tests", None),
    ("a; b; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }", COMPOUND),
    ("a; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; b;", COMPOUND),
    ("python -c \"import sys; sys.exit(3)\"", COMPOUND),
])
def test_chains_keep_zero_only_when_each_step_is_guarded(tmp_path, command, note):
    result = run(write(tmp_path, [session(), begin("c1", command), finish("c1", 0)]))
    event_ = calls(result)["c1"]
    assert event_.detail["exit_note"] == note
    assert event_.detail["exit_code"] == (None if note else 0)


def test_exit_is_never_read_from_the_output_text(tmp_path):
    output = "exit code 3 <shellId: 1 completed with exit code 3>"
    lines = [session(), begin("c1", "run"), event("tool.execution_complete", {
        "toolCallId": "c1", "success": True, "result": {"content": output}})]
    event_ = calls(run(write(tmp_path, lines)))["c1"]
    assert event_.detail["exit_code"] is None
    assert event_.detail["exit_note"] == copilot.NOTE_NO_EXIT
    assert event_.status is Status.NO_RESULT


@pytest.mark.parametrize("shell", [{}, {"exitCode": "3"}, {"exitCode": True}, {"exitCode": None}])
def test_a_complete_without_a_whole_exit_code_is_unknown(tmp_path, shell):
    lines = [session(), begin("c1", "run"), event("tool.execution_complete", {
        "toolCallId": "c1", "success": True, "shellExecution": shell, "result": {"content": ""}})]
    event_ = calls(run(write(tmp_path, lines)))["c1"]
    assert event_.detail["exit_code"] is None
    assert event_.detail["exit_note"] == copilot.NOTE_NO_EXIT
    assert event_.status is Status.NO_RESULT


def test_an_unmatched_start_is_unknown(tmp_path):
    event_ = calls(run(write(tmp_path, [session(), begin("c1", "run")])))["c1"]
    assert event_.kind is Kind.SHELL
    assert event_.detail["exit_code"] is None
    assert event_.detail["exit_note"] == NO_RESULT_NOTE
    assert event_.status is Status.NO_RESULT


def test_a_result_with_no_call_before_it_is_reported_and_not_used(tmp_path):
    result = run(write(tmp_path, [session(), finish("c9", 0)]))
    assert [e for e in result.events if e.kind is Kind.SHELL] == []
    assert [g.code for g in result.gaps] == [copilot.ORPHAN]


def test_a_malformed_line_is_reported_and_the_rest_is_read(tmp_path):
    lines = [session(), "{not json", begin("c1", "run"), finish("c1", 0), '{"type": 5, "data": {}}', "[1, 2]"]
    result = run(write(tmp_path, lines))
    assert calls(result)["c1"].detail["exit_code"] == 0
    (gap,) = result.gaps
    assert gap.code == copilot.UNREADABLE
    assert "3 lines were not whole events and were not used (lines 2, 5, 6)." in gap.text


def test_unknown_types_are_counted_and_known_ignored_types_are_not(tmp_path):
    lines = [session(), event("hook.start", {}), event("permission.requested", {}),
             event("session.usage_record", {}), event("assistant.turn_start", {}),
             event("system.message", {}), event("session.permissions_changed", {}),
             event("session.weird", {}), event("session.weird", {}), event("assistant.message", {"content": ""})]
    result = run(write(tmp_path, lines))
    assert result.unknown_types == {"session.weird": 2}
    assert result.events == []


def test_a_path_that_is_not_a_regular_file_is_refused(tmp_path):
    result = run(tmp_path)
    assert result.events == []
    assert [g.code for g in result.gaps] == [copilot.NOT_READ]
