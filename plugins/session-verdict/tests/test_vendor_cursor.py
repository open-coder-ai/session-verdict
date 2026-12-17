"""The Cursor transcript reader (cursor_transcript.py): item counts, terminal matching, unknown tools,
malformed lines."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from session_verdict import cursor_transcript as cursor
from session_verdict.model import Kind, Status

PROJECT = Path(__file__).resolve().parent / "fixtures" / "cursor" / "project"
A = "00000000-0000-4000-8000-000000000005"
B = "00000000-0000-4000-8000-000000000007"
TRANSCRIPT_A = PROJECT / "agent-transcripts" / A / f"{A}.jsonl"
TRANSCRIPT_B = PROJECT / "agent-transcripts" / B / f"{B}.jsonl"
PROBE = "python C:\\work\\example\\AppData\\Local\\Temp\\loop-review-probe.py"
PROBE_UNBUFFERED = "python -u C:\\work\\example\\AppData\\Local\\Temp\\loop-review-probe.py"


def _raw_counts(path: Path) -> Counter:
    """What the fixture holds, counted straight from its lines: text by role, tool calls by name, turn ends."""
    counts: Counter = Counter()
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if "role" not in record:
            counts["turn_ended" if record.get("type") == "turn_ended" else "other"] += 1
            continue
        for item in record["message"]["content"]:
            if item["type"] == "text":
                counts[f"{record['role']}_text"] += 1
            elif item["type"] == "tool_use":
                counts[f"tool_use:{item['name']}"] += 1
    return counts


def _kinds(events) -> Counter:
    """The event kinds of a read, by their value."""
    return Counter(event.kind.value for event in events)


def _shell(events):
    """The Shell events, in file order."""
    return [e for e in events if e.kind is Kind.SHELL]


def _terminal(folder: Path, name: str, command: str, exit_code: int | None) -> None:
    """A synthetic terminal log in the Cursor format: header, output, and a trailer only when exit_code is given."""
    text = (f'---\npid: 1\ncwd: "C:\\\\Users\\\\example\\\\work"\ncommand: {json.dumps(command)}\ntitle: "t"\n'
            f"status: {'failed' if exit_code else 'succeeded'}\nstarted_at: 2026-12-01T12:00:00.000Z\n"
            "running_for_ms: 10\n---\nout\n")
    if exit_code is not None:
        text += (f"---\nexit_code: {exit_code}\nelapsed_ms: 10\nended_at: 2026-12-01T12:00:01.000Z\n---\n")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(text.encode("utf-8"))


def test_the_fixture_session_a_has_the_item_counts_it_holds():
    read = cursor.read_transcript(TRANSCRIPT_A)
    raw = _raw_counts(TRANSCRIPT_A)
    kinds = _kinds(read.events)
    assert kinds == Counter({"human": 1, "text": 1, "shell": 5, "read": 2, "edit": 6, "tool": 3, "marker": 1})
    assert kinds["human"] == raw["user_text"] == 1
    assert kinds["text"] == raw["assistant_text"] == 1
    assert kinds["marker"] == raw["turn_ended"] == 1
    assert kinds["shell"] == raw["tool_use:Shell"] == 5
    assert kinds["read"] == raw["tool_use:Read"] + raw["tool_use:Grep"] + raw["tool_use:Glob"] == 2
    assert kinds["edit"] == raw["tool_use:Write"] + raw["tool_use:StrReplace"] == 6
    assert kinds["tool"] == raw["tool_use:CallDynamicTool"] + raw["tool_use:GetDynamicTools"] == 3
    assert read.gaps and read.gaps[0].code == cursor.NO_RESULTS


def test_the_fixture_session_b_has_the_item_counts_it_holds():
    read = cursor.read_transcript(TRANSCRIPT_B)
    raw = _raw_counts(TRANSCRIPT_B)
    kinds = _kinds(read.events)
    assert kinds["text"] == raw["assistant_text"] == 7
    assert kinds["human"] == raw["user_text"] == 1
    assert kinds["marker"] == raw["turn_ended"] == 2
    assert kinds["shell"] == raw["tool_use:Shell"] == 5
    assert kinds["edit"] == raw["tool_use:Write"] + raw["tool_use:StrReplace"] == 6
    assert kinds["read"] == raw["tool_use:Read"] + raw["tool_use:Grep"] + raw["tool_use:Glob"]
    assert kinds["tool"] == raw["tool_use:GetDynamicTools"] == 1


def test_a_shell_call_matched_to_a_terminal_log_gets_that_logs_exit_status():
    events = _shell(cursor.read_transcript(TRANSCRIPT_A).events)
    matched = [e for e in events if e.detail["terminal_log"] == "661195.txt"]
    assert len(matched) == 1
    call = matched[0]
    assert call.detail["command"] == PROBE_UNBUFFERED
    assert call.detail["exit_code"] == 0
    assert call.detail["exit_evidence"] == "derived"  # read from the log trailer text
    assert call.status is Status.COMPLETED


def test_a_nonzero_terminal_exit_is_a_failed_call(tmp_path):
    project = tmp_path / "project"
    _terminal(project / "terminals", "77.txt", PROBE_UNBUFFERED, 3)
    transcript = project / "agent-transcripts" / A / f"{A}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text((TRANSCRIPT_A.read_text(encoding="utf-8").splitlines()[8] + "\n"), encoding="utf-8")
    call = _shell(cursor.read_transcript(transcript).events)[0]
    assert (call.detail["exit_code"], call.status) == (3, Status.FAILED)


def test_a_crlf_terminal_log_matches_exactly_like_an_lf_one(tmp_path):
    """Windows Cursor logs can carry CRLF; the exit code and the match must not depend on the line ending."""
    results = []
    for ending in ("\n", "\r\n"):
        project = tmp_path / ("lf" if ending == "\n" else "crlf")
        _terminal(project / "terminals", "77.txt", PROBE_UNBUFFERED, 3)
        log = project / "terminals" / "77.txt"
        log.write_bytes(log.read_bytes().replace(b"\n", ending.encode()))
        transcript = project / "agent-transcripts" / A / f"{A}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(TRANSCRIPT_A.read_text(encoding="utf-8").splitlines()[8] + "\n", encoding="utf-8")
        call = _shell(cursor.read_transcript(transcript).events)[0]
        results.append((call.detail["exit_code"], call.status))
    assert results == [(3, Status.FAILED), (3, Status.FAILED)]


def test_an_unmatched_shell_call_is_unknown_never_zero():
    events = _shell(cursor.read_transcript(TRANSCRIPT_A).events)
    unmatched = [e for e in events if e.detail["terminal_log"] is None]
    assert len(unmatched) == 4
    for call in unmatched:
        assert call.detail["exit_code"] is None
        assert call.detail["exit_evidence"] == "none"
        assert call.status is Status.NO_RESULT
    assert {c.detail["unmatched_reason"] for c in unmatched} == {"no_terminal"}


def test_no_terminals_folder_leaves_every_shell_call_unknown_and_says_so():
    read = cursor.read_transcript(TRANSCRIPT_A, terminals=None)
    assert all(e.detail["exit_code"] is None for e in _shell(read.events))
    assert cursor.NO_TERMINALS in [g.code for g in read.gaps]


def test_a_command_run_twice_in_one_transcript_is_never_matched(tmp_path):
    project = tmp_path / "project"
    _terminal(project / "terminals", "1.txt", PROBE, 0)
    transcript = project / "agent-transcripts" / A / f"{A}.jsonl"
    transcript.parent.mkdir(parents=True)
    lines = TRANSCRIPT_A.read_text(encoding="utf-8").splitlines(keepends=True)
    transcript.write_text("".join(lines[i] for i in (4, 6)), encoding="utf-8")  # original lines 52 and 54
    calls = _shell(cursor.read_transcript(transcript).events)
    assert [c.detail["unmatched_reason"] for c in calls] == ["ambiguous_call", "ambiguous_call"]
    assert all(c.detail["exit_code"] is None for c in calls)


def test_a_terminal_log_with_no_trailer_is_unfinished_and_not_used(tmp_path):
    project = tmp_path / "project"
    _terminal(project / "terminals", "2.txt", PROBE_UNBUFFERED, None)
    read = cursor.read_transcript(TRANSCRIPT_A, terminals=project / "terminals")
    call = next(e for e in _shell(read.events) if e.detail["command"] == PROBE_UNBUFFERED)
    assert call.detail["exit_code"] is None
    assert call.detail["unmatched_reason"] == "unfinished_terminal"


def test_an_unknown_tool_is_kept_as_a_tool_event_and_counted():
    read = cursor.read_transcript(TRANSCRIPT_A)
    tools = [e for e in read.events if e.kind is Kind.TOOL]
    assert [e.name for e in tools] == ["GetDynamicTools", "CallDynamicTool", "CallDynamicTool"]
    assert read.unknown_types == {"tool:GetDynamicTools": 1, "tool:CallDynamicTool": 2}
    assert all(e.status is Status.NO_RESULT for e in tools)


def test_a_malformed_line_is_reported_and_the_rest_is_read(tmp_path):
    first = TRANSCRIPT_A.read_text(encoding="utf-8").splitlines()[0]
    bad = ["{not json", "[1, 2]", json.dumps({"role": "assistant"})]
    good = json.dumps({"role": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}})
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("\n".join([first, *bad, good]) + "\n", encoding="utf-8")
    read = cursor.read_transcript(transcript, terminals=None)
    codes = [g.code for g in read.gaps]
    assert cursor.UNREADABLE in codes
    assert cursor.MALFORMED in codes
    assert _kinds(read.events) == Counter({"human": 1, "text": 1})


def test_a_missing_file_gives_one_gap_and_no_events(tmp_path):
    read = cursor.read_transcript(tmp_path / "absent.jsonl")
    assert read.events == []
    assert [g.code for g in read.gaps] == [cursor.REFUSED]
