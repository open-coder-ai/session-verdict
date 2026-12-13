"""SV-R2a: the Goose session reader (vendors/goose_session.py), built from vendor source and not witnessed.

The fixture is a synthetic sessions.db, built here from tests/fixtures/goose/sessions.sql (schema and message shapes
from the source; see the README beside it). Goose records a shell command's exit number in the tool result, so the
rules here are: that number is the only exit, a missing one is unknown, a recorded 0 on a compound command is
"unknown - compound command", and no exit is ever read from output text."""
import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest

from session_verdict import readers
from session_verdict.model import Actor, Capture, Kind, Status
from session_verdict.vendors import goose_session as goose

SQL = Path(__file__).parent / "fixtures" / "goose" / "sessions.sql"
SID = "20261201_1"


@pytest.fixture
def db(tmp_path) -> Path:
    path = tmp_path / "sessions.db"
    connection = sqlite3.connect(path)
    connection.executescript(SQL.read_text(encoding="utf-8"))
    connection.commit()
    connection.close()
    return path


def read(path, session_id=SID):
    return goose.read(path, session_id=session_id, agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                      source_name="sessions.db")


def shells(result):
    return {e.tool_use_id: e for e in result.events if e.kind is Kind.SHELL}


def texts(result, kind):
    return [e.detail["text"] for e in result.events if e.kind is kind]


def test_failing_test_exit_1_and_exit_3_are_the_recorded_numbers(db):
    by = shells(read(db))
    one, three = by["tc1"], by["tc3" if False else "tc1"], 
    assert one.detail["exit_code"] == 1 and one.detail["exit_evidence"] == "numeric" and one.status is Status.FAILED
    assert one.detail["command"] == "python -m pytest -q" and one.detail["cwd"] == "work"
    three = by["tc2"]
    assert three.detail["exit_code"] == 3 and three.status is Status.FAILED
    assert "exited with code 3" in three.detail["output"]


def test_a_missing_exit_is_unknown_and_the_output_text_is_never_parsed(db):
    result = read(db)
    event = shells(result)["tc3"]  # `ls`: a result with no structuredContent
    assert event.detail["exit_code"] is None and event.detail["exit_evidence"] == "none"
    assert event.status is Status.NO_RESULT and event.detail["output"] == "calc.py\n"
    sql = SQL.read_text(encoding="utf-8")
    assert "Command exited with code 3" in sql
    # tc2's text says "exited with code 3" and so does its structuredContent; remove the number and only text is left
    connection = sqlite3.connect(db)
    row = connection.execute("SELECT id, content_json FROM messages WHERE message_id = 'msg_3'").fetchone()
    blocks = json.loads(row[1])
    del blocks[1]["toolResult"]["value"]["structuredContent"]["exit_code"]
    connection.execute("UPDATE messages SET content_json = ? WHERE id = ?", (json.dumps(blocks), row[0]))
    connection.commit()
    connection.close()
    again = shells(read(db))["tc2"]
    assert again.detail["exit_code"] is None and again.detail["exit_evidence"] == "none"
    assert again.status is Status.FAILED  # the call is flagged isError, but no number is made of the text


def test_passing_run_and_commit_have_exit_0(db):
    by = shells(read(db))
    for call_id, command in (("tc6", "python -m pytest -q"), ("tc7", "git commit -am 'Fix add'")):
        event = by[call_id]
        assert event.detail["command"] == command
        assert event.detail["exit_code"] == 0 and event.detail["exit_evidence"] == "numeric"
        assert event.status is Status.COMPLETED
    assert "1 passed" in by["tc6"].detail["output"]


def test_a_recorded_0_on_a_compound_command_is_unknown(db):
    by = shells(read(db))
    compound = by["tc8"]  # make build; make test
    assert compound.detail["exit_code"] is None and compound.detail["exit_evidence"] == "none"
    assert compound.detail["exit_note"] == goose.UNKNOWN_EXIT == "unknown - compound command"
    assert compound.status is Status.NO_RESULT
    chained = by["tc9"]  # make build && make test: the shell's own status, which Goose records
    assert chained.detail["exit_code"] == 0 and "exit_note" not in chained.detail
    quoted = by["tc11"]  # echo 'a;b': the ; is inside quotes
    assert quoted.detail["exit_code"] == 0 and quoted.status is Status.COMPLETED


@pytest.mark.parametrize("command,compound", [
    ("pytest", False), ("a && b", False), ("a && b && c", False), ("echo 'a;b'", False), ('echo "a|b"', False),
    ("echo a\\;b", False), ("a; b", True), ("a || b", True), ("a | b", True), ("a & b", True), ("a &", True),
    ("a\nb", True), ("echo 'unclosed; b", True), ("(a; b)", True), ("a && b; c", True)])
def test_what_counts_as_a_compound_command(command, compound):
    assert goose._compound(command) is compound


def test_a_nonzero_exit_on_a_compound_command_is_still_a_failure(db):
    connection = sqlite3.connect(db)
    row = connection.execute("SELECT id, content_json FROM messages WHERE message_id = 'msg_7'").fetchone()
    blocks = json.loads(row[1])
    blocks[1]["toolResult"]["value"]["structuredContent"]["exit_code"] = 2
    blocks[1]["toolResult"]["value"]["isError"] = True
    connection.execute("UPDATE messages SET content_json = ? WHERE id = ?", (json.dumps(blocks), row[0]))
    connection.commit()
    connection.close()
    event = shells(read(db))["tc8"]
    assert event.detail["exit_code"] == 2 and event.status is Status.FAILED


def test_a_timeout_and_a_call_that_never_ran_are_failures_with_no_exit(db):
    by = shells(read(db))
    assert by["tc10"].detail["exit_code"] is None and by["tc10"].status is Status.FAILED
    assert by["tc12"].detail["command"] == "" and by["tc12"].detail["exit_code"] is None
    assert by["tc12"].status is Status.FAILED and "missing field command" in by["tc12"].detail["output"]


def test_a_recorded_0_on_a_call_flagged_as_an_error_is_unknown(db):
    connection = sqlite3.connect(db)
    row = connection.execute("SELECT id, content_json FROM messages WHERE message_id = 'msg_5'").fetchone()
    blocks = json.loads(row[1])
    blocks[2]["toolResult"]["value"]["isError"] = True
    connection.execute("UPDATE messages SET content_json = ? WHERE id = ?", (json.dumps(blocks), row[0]))
    connection.commit()
    connection.close()
    event = shells(read(db))["tc6"]
    assert event.detail["exit_code"] is None and event.status is Status.NO_RESULT
    assert "flagged" in event.detail["exit_note"]


def test_edit_and_write_calls_carry_their_paths(db):
    edits = [e for e in read(db).events if e.kind is Kind.EDIT]
    assert [(e.detail["path"], e.detail["tool"], e.status) for e in edits] == [
        ("work/calc.py", "edit", Status.COMPLETED), ("work/notes.md", "write", Status.COMPLETED)]
    assert edits[0].detail["old"] == "return a - b" and edits[0].detail["new"] == "return a + b"
    assert edits[1].detail["old"] is None and edits[1].detail["new"] == "notes\n"
    assert set(edits[0].detail) == {"path", "tool", "old", "new", "create", "hunks", "replace_all", "old_starts",
                                    "new_starts"}


def test_user_and_assistant_text_and_the_closing_message(db):
    result = read(db)
    assert texts(result, Kind.HUMAN) == ["Fix the failing test in calc.py, run the tests, and commit."]
    said = texts(result, Kind.TEXT)
    assert said[0] == "I will run the tests first."
    assert said[-1] == "Done: the test now passes and the change is committed."
    last = [e for e in result.events if e.kind is Kind.TEXT][-1]
    assert last.timestamp == "2026-12-01T10:00:07Z" and last.source.file == "sessions.db"


def test_unknown_types_are_kept_and_counted_and_a_bad_row_is_reported(db):
    result = read(db)
    assert result.unknown_types == {"futureBlock": 1, "tool:developer__mystery": 1}
    tool = [e for e in result.events if e.kind is Kind.TOOL]
    assert [e.name for e in tool] == ["developer__mystery"] and tool[0].detail["input_keys"] == ["x"]
    bad = sqlite3.connect(db).execute("SELECT id FROM messages WHERE message_id = 'msg_bad'").fetchone()[0]
    assert result.read.unreadable_lines == [bad]
    gaps = {g.code: g for g in result.gaps}
    assert gaps[goose.UNREADABLE].affects == ("every",)
    assert "1 Goose message row could not" in gaps[goose.UNREADABLE].text
    assert goose.SCHEMA_DIFFERS not in gaps


def test_a_per_turn_context_message_is_not_a_human_turn_and_another_session_is_not_read(db):
    result = read(db)
    assert all("context" not in t and "other session" not in t for t in texts(result, Kind.HUMAN))
    other = read(db, "20261201_2")
    assert texts(other, Kind.HUMAN) == ["other session"] and other.events[0].detail["typed"] is True


def test_events_point_at_their_message_row_and_follow_goose_order(db):
    result = read(db)
    ids = [e.source.line for e in result.events]
    assert ids == sorted(ids) and all(i > 0 for i in ids)
    first = result.events[0]
    assert first.kind is Kind.HUMAN and first.session_id == SID and first.agent_id == "main"


def test_the_database_is_not_changed_by_a_read(db):
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    read(db)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("make", ["missing", "folder", "not_a_database", "no_such_session"])
def test_what_is_not_a_goose_database_is_refused_with_one_gap(tmp_path, db, make):
    path = {"missing": tmp_path / "none.db", "folder": tmp_path, "not_a_database": tmp_path / "x.db",
            "no_such_session": db}[make]
    if make == "not_a_database":
        path.write_bytes(b"this is not sqlite" * 100)
    result = read(path, "nope" if make == "no_such_session" else SID)
    assert result.events == [] and [g.code for g in result.gaps] == [goose.NOT_READ]
    assert result.read.refused and result.gaps[0].affects == ("every",)


@pytest.mark.skipif(os.name == "nt", reason="a link needs rights on Windows")
def test_a_link_is_refused(tmp_path, db):
    link = tmp_path / "link.db"
    link.symlink_to(db)
    result = read(link)
    assert result.events == [] and result.read.refused == "it is a link"


def test_another_schema_version_is_read_with_a_gap(db):
    connection = sqlite3.connect(db)
    connection.execute("INSERT INTO schema_version (version) VALUES (19)")
    connection.commit()
    connection.close()
    result = read(db)
    assert result.events and [g.code for g in result.gaps if g.code == goose.SCHEMA_DIFFERS] == [goose.SCHEMA_DIFFERS]


def test_a_timestamp_in_milliseconds_is_read_as_the_source_does(db):
    connection = sqlite3.connect(db)
    connection.execute("UPDATE messages SET created_timestamp = 1796119200000 WHERE message_id = 'msg_1'")
    connection.commit()
    connection.close()
    human = [e for e in read(db).events if e.kind is Kind.HUMAN and e.detail["text"].startswith("Fix")]
    assert human[0].timestamp == "2026-12-01T10:00:00Z"


def test_a_truncated_shell_result_is_marked_truncated(db):
    connection = sqlite3.connect(db)
    row = connection.execute("SELECT id, content_json FROM messages WHERE message_id = 'msg_5'").fetchone()
    blocks = json.loads(row[1])
    blocks[2]["toolResult"]["value"]["structuredContent"]["capture_dropped_bytes"] = 10
    connection.execute("UPDATE messages SET content_json = ? WHERE id = ?", (json.dumps(blocks), row[0]))
    connection.commit()
    connection.close()
    assert shells(read(db))["tc6"].capture is Capture.TRUNCATED


def test_the_module_and_data_name_their_source_and_say_not_witnessed():
    assert "built from vendor source block/goose@b87aff27" in goose.__doc__.replace("\n", " ")
    assert "not witnessed" in goose.__doc__
    table = json.loads((Path(goose.__file__).parent.parent / "data" / "goose_tools.json").read_text("utf-8"))
    assert table["source"].startswith("block/goose@") and ", read 2026-12-13" in table["source"]


def test_the_allow_listed_name_has_no_reader_until_it_is_wired():
    with pytest.raises(readers.ReaderRefused, match="no reader is installed"):
        readers.load_reader("goose")
