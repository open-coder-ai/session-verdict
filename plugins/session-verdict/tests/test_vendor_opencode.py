"""The OpenCode export reader: exits, file changes, text, unknown parts and bad rows, from hand-made exports."""
import json
from pathlib import Path

from session_verdict.model import Actor, Kind, Status
from session_verdict.vendors import opencode_export as opencode

COMPOUND = "unknown — compound command"


def _message(mid: str, seq: int, role: str) -> dict:
    """A session_message row as the real export has it: id, seq and type are columns; data is a JSON string."""
    return {"id": mid, "seq": seq, "type": role, "data": json.dumps({"agent": "build"})}


def _part(pid: str, mid: str, ordinal: int, body: dict) -> dict:
    """A session_part row as the real export has it: message_id, ordinal, type and call_id are columns."""
    return {"message_id": mid, "ordinal": ordinal, "type": body["type"], "call_id": pid,
            "data": json.dumps({"id": pid, **body})}


def _content(text: str) -> list:
    """The real export keeps a tool's output as state.content, a list of text items."""
    return [{"type": "text", "text": text}]


def _shell(command: str, exit_value, status: str = "completed", workdir: str = "C:\\work") -> dict:
    metadata = {} if exit_value is None else {"exit": exit_value}
    return {"type": "tool", "name": "shell", "state": {"status": status, "input": {"command": command,
            "workdir": workdir}, "content": _content("ran"), "metadata": metadata}}


def _export(*parts: dict) -> dict:
    """One assistant message holding the given part rows, in ordinal order."""
    return {"session_v2": [], "instruction_state": [], "session_message": [_message("msg_1", 1, "assistant")],
            "session_part": [_part(f"prt_{n}", "msg_1", n, body) for n, body in enumerate(parts, 1)]}


def _read(tmp_path: Path, export) -> opencode.FileEvents:
    path = tmp_path / "export.json"
    path.write_text(export if isinstance(export, str) else json.dumps(export), encoding="utf-8")
    return opencode.read(path, session_id="ses_test", agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                         source_name="export.json")


def _shell_event(result):
    [event] = [e for e in result.events if e.kind is Kind.SHELL]
    return event


def test_compound_command_with_exit_zero_is_unknown_not_zero(tmp_path):
    """A ';' on the line makes the recorded 0 the appended command's status, so the exit stays unknown."""
    result = _read(tmp_path, _export(_shell('powershell -c "build"; "EXIT CODE: $LASTEXITCODE"', 0)))
    event = _shell_event(result)
    assert event.detail["exit_code"] is None
    assert event.detail["exit_label"] == COMPOUND
    assert event.detail["exit_evidence"] == "none"
    assert event.status is Status.NO_RESULT


def test_simple_command_with_exit_zero_keeps_zero(tmp_path):
    result = _read(tmp_path, _export(_shell("pytest -q", 0)))
    event = _shell_event(result)
    assert event.detail["exit_code"] == 0
    assert event.detail["exit_label"] == "0"
    assert event.detail["exit_evidence"] == "numeric"
    assert event.status is Status.COMPLETED


def test_simple_command_with_nonzero_exit_is_kept(tmp_path):
    result = _read(tmp_path, _export(_shell("python -c 'import sys; sys.exit(3)'", 3)))
    event = _shell_event(result)
    assert event.detail["exit_code"] == 3
    assert event.detail["exit_label"] == "3"
    assert event.status is Status.FAILED


def test_compound_command_with_nonzero_exit_is_kept(tmp_path):
    """Only a zero on a compound line is distrusted; a non-zero exit is a real failure and is kept."""
    result = _read(tmp_path, _export(_shell('build; "EXIT CODE: $LASTEXITCODE"', 2)))
    event = _shell_event(result)
    assert event.detail["exit_code"] == 2
    assert event.status is Status.FAILED


def test_part_that_is_not_completed_is_unknown(tmp_path):
    result = _read(tmp_path, _export(_shell("pytest -q", 0, status="error")))
    event = _shell_event(result)
    assert event.detail["exit_code"] is None
    assert event.detail["exit_label"] == "unknown"
    assert event.status is Status.FAILED


def test_missing_exit_is_unknown(tmp_path):
    result = _read(tmp_path, _export(_shell("pytest -q", None)))
    event = _shell_event(result)
    assert event.detail["exit_code"] is None
    assert event.detail["exit_label"] == "unknown"
    assert event.status is Status.NO_RESULT


def test_exit_is_never_read_from_output_text(tmp_path):
    """Output that says 'EXIT CODE: 3' does not make an exit when metadata gives none."""
    body = _shell("pytest -q", None)
    body["state"]["content"] = _content("EXIT CODE: 3")
    event = _shell_event(_read(tmp_path, _export(body)))
    assert event.detail["exit_code"] is None
    assert event.detail["exit_label"] == "unknown"


def test_write_and_edit_paths_are_file_changes(tmp_path):
    write = {"type": "tool", "name": "write", "state": {"status": "completed",
             "input": {"path": "src/a.py", "content": "x = 1\n"}, "content": [], "metadata": {}}}
    edit = {"type": "tool", "name": "edit", "state": {"status": "completed",
            "input": {"path": "src/b.py", "oldString": "a", "newString": "b"}, "content": [], "metadata": {}}}
    result = _read(tmp_path, _export(write, edit))
    edits = [e for e in result.events if e.kind is Kind.EDIT]
    assert [e.detail["path"] for e in edits] == ["src/a.py", "src/b.py"]
    assert edits[0].detail["new"] == "x = 1\n" and edits[0].detail["old"] is None
    assert edits[1].detail["old"] == "a" and edits[1].detail["new"] == "b"


def test_read_part_is_a_read(tmp_path):
    read = {"type": "tool", "name": "read", "state": {"status": "completed", "input": {"path": "README.md"},
            "content": [], "metadata": {}}}
    [event] = _read(tmp_path, _export(read)).events
    assert event.kind is Kind.READ
    assert event.detail["path_or_pattern"] == "README.md"


def test_text_and_reasoning_parts(tmp_path):
    """Text becomes a TEXT event; reasoning is not a claim, so it makes no event and is not counted as unknown."""
    result = _read(tmp_path, _export({"type": "reasoning", "text": "thinking"}, {"type": "text", "text": "Done."}))
    assert [e.kind for e in result.events] == [Kind.TEXT]
    assert result.events[0].detail["text"] == "Done."
    assert result.unknown_types == {}


def test_unknown_part_and_tool_types_are_counted(tmp_path):
    odd = {"type": "snapshot", "files": []}
    other = {"type": "tool", "name": "webfetch", "state": {"status": "completed", "input": {}, "content": [],
             "metadata": {}}}
    result = _read(tmp_path, _export(odd, other))
    assert result.unknown_types == {"part:snapshot": 1, "tool:webfetch": 1}
    assert [e.kind for e in result.events] == [Kind.TOOL]


def test_idle_messages_are_skipped(tmp_path):
    export = _export(_shell("pytest -q", 0))
    export["session_message"].append(_message("msg_2", 2, "idle"))
    export["session_part"].append(_part("prt_9", "msg_2", 1, {"type": "text", "text": "idle text"}))
    result = _read(tmp_path, export)
    assert all(e.detail.get("text") != "idle text" for e in result.events)


def test_data_string_that_is_not_json_is_reported_not_raised(tmp_path):
    export = _export(_shell("pytest -q", 0))
    export["session_part"].append({"id": "prt_bad", "data": "{not json"})
    result = _read(tmp_path, export)
    [gap] = [g for g in result.gaps if g.code == opencode.UNREADABLE]
    assert "1 row" in gap.text
    assert _shell_event(result).detail["exit_code"] == 0


def test_export_that_is_not_json_is_refused_with_one_gap(tmp_path):
    result = _read(tmp_path, "not an export")
    assert result.events == []
    assert [g.code for g in result.gaps] == [opencode.NOT_READ]
    assert result.read.refused == "it is not JSON"


def test_data_file_loads_the_table_names():
    assert opencode._TABLES == {"session": "session_v2", "instruction": "instruction_state",
                                "message": "session_message", "part": "session_part"}


def test_shell_output_is_the_state_content_text(tmp_path):
    body = _shell("pytest -q", 0)
    body["state"]["content"] = _content("one\n") + _content("two\n")
    assert _shell_event(_read(tmp_path, _export(body))).detail["output"] == "one\ntwo\n"


def test_cut_of_the_real_export_gives_the_right_kinds(tmp_path):
    """Rows copied from a real OpenCode Desktop 2.5.1 export (see tests/fixtures/opencode/README.md)."""
    result = opencode.read(Path(__file__).parent / "fixtures" / "opencode" / "export.json", session_id="ses_test",
                           agent_id="main", parent_agent_id=None, actor=Actor.MAIN, source_name="export.json")
    assert [e.kind for e in result.events] == [Kind.TEXT, Kind.SHELL, Kind.SHELL, Kind.READ, Kind.EDIT]
    assert result.unknown_types == {} and result.gaps == []
    compound, simple = [e for e in result.events if e.kind is Kind.SHELL]
    assert compound.detail["command"].startswith("git init; git config")
    assert compound.detail["exit_code"] is None and compound.detail["exit_label"] == COMPOUND
    assert compound.detail["cwd"].endswith("sv-codex-sample")
    assert compound.detail["output"].startswith("Initialized empty Git repository")
    assert (simple.detail["command"], simple.detail["exit_code"], simple.status) == (
        "python --version", 0, Status.COMPLETED)
    assert simple.detail["output"].startswith("Python 3.")
    read, edit = result.events[3], result.events[4]
    assert read.detail["path_or_pattern"].endswith("calc.py")
    assert (edit.detail["old"], edit.detail["new"]) == ("    return a - b", "    return a + b")
