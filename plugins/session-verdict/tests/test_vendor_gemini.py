"""SV-R2a: the Gemini CLI session reader (vendors/gemini_session.py), built from vendor source and not witnessed.

The fixture is synthetic, written from the chat-recording schema (tests/fixtures/gemini/README.md). Gemini CLI does
not store a shell command's exit status in its session file, so the rules here are: no shell command has an exit
number, the output text is never parsed for one, and what the file does record (status, command, folder, edits, text)
is read as it is."""
import json
from pathlib import Path

import pytest

from session_verdict.model import Actor, Kind, Status
from session_verdict.vendors import gemini_session as gemini

FIXTURE = Path(__file__).parent / "fixtures" / "gemini" / "session-2026-12-01T10-00-11111111.jsonl"
SID = "11111111-2222-4333-8444-555555555555"


def read(path=FIXTURE):
    return gemini.read(path, session_id=SID, agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                       source_name="session.jsonl")


def shells(result):
    return {e.tool_use_id: e for e in result.events if e.kind is Kind.SHELL}


def write(tmp_path, *records) -> Path:
    path = tmp_path / "s.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def msg(mid, kind="gemini", content="x", **more):
    return {"id": mid, "timestamp": "2026-12-01T10:00:00.000Z", "type": kind, "content": content, **more}


def texts(result, kind):
    return [e.detail["text"] for e in result.events if e.kind is kind]


def test_no_shell_command_has_an_exit_number_whatever_its_output_says():
    result = read()
    found = [e for e in result.events if e.kind is Kind.SHELL]
    assert len(found) == 6
    for event in found:
        assert event.detail["exit_code"] is None
        assert event.detail["exit_evidence"] == "none"
        assert event.detail["exit_note"] == gemini.EXIT_NOTE
    assert "Exit Code: 1" in shells(result)["call_1_0"].detail["output"]


def test_failing_test_exit_1_and_exit_3_are_unknown_not_read_from_text():
    by = shells(read())
    first = by["call_1_0"]
    assert "1 failed" in first.detail["output"]  # the output is kept as text...
    assert first.detail["exit_code"] is None  # ...but the "Exit Code: 1" in it is never an exit
    assert first.status is Status.NO_RESULT  # `success` is also recorded for a command that exited non-zero
    three = by["call_1_1"]
    assert "Exit Code: 3" in three.detail["output"]
    assert three.detail["exit_code"] is None and three.status is Status.NO_RESULT


def test_a_call_with_no_command_is_a_failed_call_with_an_empty_command():
    event = shells(read())["call_1_2"]
    assert event.detail["command"] == "" and event.detail["exit_code"] is None
    assert event.status is Status.FAILED and "Missing required parameter" in event.detail["output"]


def test_the_folder_is_the_calls_dir_path_and_none_when_it_gave_none():
    by = shells(read())
    assert by["call_1_1"].detail["cwd"] == "work"
    assert by["call_1_2"].detail["cwd"] is None


def test_passing_run_result_arrives_by_patch_and_has_no_exit_either():
    scheduled = [e for e in read().events if e.kind is Kind.SHELL and e.tool_use_id == "call_3_0"]
    assert len(scheduled) == 1
    event = scheduled[0]
    assert "1 passed" in event.detail["output"]  # the $patch put the result on the call
    assert event.detail["exit_code"] is None and event.status is Status.NO_RESULT  # its status stayed `scheduled`


def test_commit_and_compound_commands_are_shell_events_with_unknown_exit():
    by = shells(read())
    commit = by["call_3_1"]
    assert commit.detail["exit_code"] is None and "abc1234" in commit.detail["output"]
    compound = by["call_3_2"]
    assert compound.detail["exit_code"] is None and compound.detail["exit_evidence"] == "none"


def test_edit_write_and_read_calls_carry_their_paths():
    result = read()
    edits = [e for e in result.events if e.kind is Kind.EDIT]
    assert [(e.detail["path"], e.detail["tool"], e.status) for e in edits] == [
        ("work/calc.py", "replace", Status.COMPLETED), ("work/notes.md", "write_file", Status.COMPLETED)]
    assert edits[0].detail["old"] == "return a - b" and edits[0].detail["new"] == "return a + b"
    assert edits[0].detail["create"] is False and edits[0].detail["replace_all"] is False
    assert edits[1].detail["old"] is None and edits[1].detail["new"] == "notes\n"
    assert set(edits[0].detail) == {"path", "tool", "old", "new", "create", "hunks", "replace_all", "old_starts",
                                    "new_starts"}
    reads = [e for e in result.events if e.kind is Kind.READ]
    assert [e.detail["path_or_pattern"] for e in reads] == ["work/calc.py"]


def test_user_and_assistant_text_and_the_closing_message():
    result = read()
    assert texts(result, Kind.HUMAN) == ["Fix the failing test in calc.py, run the tests, and commit."]
    said = texts(result, Kind.TEXT)
    assert said[0] == "I will run the tests first."
    assert "Tests pass and the fix is committed." in said  # a $patch replaced the content of m4
    assert said[-1] == "Done: the test now passes and the change is committed."
    last_text = [e for e in result.events if e.kind is Kind.TEXT][-1]
    assert last_text.source.file == "session.jsonl" and last_text.timestamp == "2026-12-01T10:00:13.000Z"


def test_a_rewound_message_is_gone_and_an_info_message_is_a_marker():
    result = read()
    assert "one more thing" not in texts(result, Kind.HUMAN)
    markers = [e for e in result.events if e.kind is Kind.MARKER]
    assert [m.detail for m in markers] == [{"subtype": "info"}]


def test_unknown_types_are_kept_and_counted_and_bad_lines_are_reported():
    result = read()
    assert result.unknown_types == {"future_kind": 1, "(unrecognised record)": 1, "tool:mystery_tool": 1}
    tool = [e for e in result.events if e.kind is Kind.TOOL]
    assert [e.name for e in tool] == ["mystery_tool"] and tool[0].detail["input_keys"] == ["x"]
    assert result.read.unreadable_lines and len(result.read.unreadable_lines) == 1
    codes = {g.code: g for g in result.gaps}
    assert codes[gemini.UNREADABLE].affects == ("every",)
    assert codes[gemini.EXIT_NOT_RECORDED].affects == ()
    assert "does not save" in codes[gemini.EXIT_NOT_RECORDED].text


def test_a_file_that_is_missing_or_a_folder_is_refused_with_one_gap(tmp_path):
    for path in (tmp_path / "none.jsonl", tmp_path):
        result = read(path)
        assert result.events == [] and [g.code for g in result.gaps] == [gemini.NOT_READ]
        assert result.read.refused


def test_replay_follows_the_loaders_rules(tmp_path):
    path = write(tmp_path,
                 {"sessionId": "s", "projectHash": "h"},
                 msg("a", "user", "one"), msg("b", "gemini", "two"), msg("c", "gemini", "three"),
                 msg("b", "gemini", "two again"),  # a message written twice is the later one, in its first place
                 {"$patch": {"orderIds": ["c", "a"]}},
                 {"$patch": {"removeIds": ["zzz"]}},
                 {"$rewindTo": "nowhere"})
    assert read(path).events == []  # a rewind to an unknown id clears every message
    path = write(tmp_path, msg("a", "user", "one"), msg("b", "gemini", "two"), msg("c", "gemini", "three"),
                 msg("b", "gemini", "two again"), {"$patch": {"orderIds": ["c", "a"]}})
    result = read(path)
    assert [e.detail["text"] for e in result.events] == ["two again", "three", "one"]  # unlisted first, then ordered
    path = write(tmp_path, msg("a", "user", "one"), {"$set": {"messages": [msg("n", "gemini", "legacy")]}},
                 {"$patch": {"removeIds": ["n"]}}, msg("o", "gemini", "kept"))
    assert texts(read(path), Kind.TEXT) == ["kept"]


def test_a_tool_result_patch_and_an_unknown_status(tmp_path):
    call = {"id": "t1", "name": "run_shell_command", "args": {"command": "ls"}, "status": "weird",
            "timestamp": "2026-12-01T10:00:00.000Z"}
    path = write(tmp_path, msg("a", "gemini", "", toolCalls=[call, "junk", {"id": "t2"}]),
                 {"$patch": {"id": "a", "toolCalls": [{"id": "t1", "result": [
                     {"functionResponse": {"id": "t1", "name": "run_shell_command", "response": {"output": "hi"}}}]}]}})
    result = read(path)
    (event,) = [e for e in result.events if e.kind is Kind.SHELL]
    assert event.detail["output"] == "hi" and event.status is Status.NO_RESULT
    assert result.unknown_types == {"tool status:weird": 1, "(unrecognised tool call)": 2}


@pytest.mark.parametrize("status,expected", [("error", Status.FAILED), ("cancelled", Status.INTERRUPTED),
                                              ("success", Status.NO_RESULT), ("executing", Status.NO_RESULT)])
def test_shell_status_comes_from_the_calls_own_status_never_an_exit(tmp_path, status, expected):
    call = {"id": "t1", "name": "run_shell_command", "args": {"command": "true", "is_background": True},
            "status": status, "result": [{"functionResponse": {"response": {"output": "Exit Code: 0"}}}]}
    (event,) = [e for e in read(write(tmp_path, msg("a", "gemini", "", toolCalls=[call]))).events
                if e.kind is Kind.SHELL]
    assert event.status is expected and event.detail["exit_code"] is None and event.detail["background"] is True


def test_invisible_characters_are_dropped_and_counted(tmp_path):
    result = read(write(tmp_path, msg("a", "user", "hi\u200bthere")))
    assert texts(result, Kind.HUMAN) == ["hithere"] and result.invisible_removed == 1


def test_the_module_and_data_name_their_source_and_say_not_witnessed():
    assert "built from vendor source google-gemini/gemini-cli@1ae374fd" in gemini.__doc__.replace("\n", " ")
    assert "not witnessed" in gemini.__doc__
    table = json.loads((Path(gemini.__file__).parent.parent / "data" / "gemini_tools.json").read_text("utf-8"))
    assert table["source"].startswith("google-gemini/gemini-cli@") and ", read 2026-12-13" in table["source"]
