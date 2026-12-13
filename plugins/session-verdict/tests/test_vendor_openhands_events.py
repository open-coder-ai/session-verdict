"""SV-R2b: the OpenHands reader (vendors/openhands.py), built from vendor source and not witnessed.

The fixture in tests/fixtures/openhands is synthetic, written by hand from OpenHands/software-agent-sdk, so these tests
show that the reader follows that source's shape, not that a real session reads this way."""
import json
import shutil
from pathlib import Path

import pytest

from session_verdict.model import Actor, Capture, Kind, Status
from session_verdict.vendors import openhands_events as openhands

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "openhands" / "conversation"


def read(folder=FIXTURE):
    return openhands.read(folder, session_id="s", agent_id="a", parent_agent_id=None, actor=Actor.MAIN,
                          source_name="oh")


def shells(result):
    return [e for e in result.events if e.kind is Kind.SHELL]


def by_command(result, command):
    return next(e for e in shells(result) if e.detail["command"] == command)


@pytest.fixture
def copy(tmp_path):
    target = tmp_path / "conv"
    shutil.copytree(FIXTURE, target)
    return target


def event_file(folder, index):
    return next((folder / "events").glob(f"event-{index:05d}-*.json"))


def test_module_names_its_source_and_that_it_is_not_witnessed():
    lines = [line.strip() for line in openhands.__doc__.splitlines()]
    assert "Source: built from vendor source OpenHands/software-agent-sdk@f6981870a2d10487edd3b577fca6a5f3cb69dd5f, " \
           "read 2026-12-13; not witnessed" in lines
    assert "not witnessed" in json.loads(Path(openhands.__file__).parent.parent.joinpath(
        "data", "openhands_events.json").read_text(encoding="utf-8"))["source"]


def test_failing_test_exit_1_and_exit_3_are_the_recorded_numbers():
    result = read()
    first = shells(result)[0]
    assert (first.detail["exit_code"], first.status, first.detail["exit_evidence"]) == (1, Status.FAILED, "numeric")
    three = by_command(result, "python check_exit.py")
    assert (three.detail["exit_code"], three.status) == (3, Status.FAILED)


def test_command_not_found_keeps_exit_127():
    event = by_command(read(), "nosuchtool --version")
    assert (event.detail["exit_code"], event.status) == (127, Status.FAILED)


def test_missing_exit_is_unknown_not_success():
    event = by_command(read(), "git status --short")
    assert event.detail["exit_code"] is None
    assert event.detail["exit_evidence"] == "none"
    assert event.status is Status.NO_RESULT


def test_compound_command_that_recorded_0_is_unknown():
    event = by_command(read(), "python -m pytest -q; echo done")
    assert event.detail["exit_code"] is None
    assert event.detail["exit_evidence"] == "none"
    assert event.detail["exit_note"] == "unknown — compound command"
    assert event.status is Status.NO_RESULT


def test_compound_command_with_a_nonzero_exit_is_still_a_failure(copy):
    path = event_file(copy, 7)  # the observation of the compound command
    data = json.loads(path.read_text(encoding="utf-8"))
    data["observation"]["exit_code"] = 2
    data["observation"]["metadata"]["exit_code"] = 2
    path.write_text(json.dumps(data), encoding="utf-8")
    event = by_command(read(copy), "python -m pytest -q; echo done")
    assert (event.detail["exit_code"], event.status) == (2, Status.FAILED)
    assert "exit_note" not in event.detail


def test_exit_is_never_read_from_output_text(copy):
    path = event_file(copy, 9)  # git status: no recorded exit
    data = json.loads(path.read_text(encoding="utf-8"))
    data["observation"]["content"][0]["text"] = "[Command finished with exit code 0]\nexit code 0"
    path.write_text(json.dumps(data), encoding="utf-8")
    event = by_command(read(copy), "git status --short")
    assert event.detail["exit_code"] is None and event.status is Status.NO_RESULT


def test_minus_one_means_unfinished_and_is_unknown(copy):
    path = event_file(copy, 9)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["observation"]["exit_code"] = -1
    data["observation"]["metadata"]["exit_code"] = -1
    path.write_text(json.dumps(data), encoding="utf-8")
    assert by_command(read(copy), "git status --short").detail["exit_code"] is None


def test_a_boolean_or_text_exit_is_not_a_number(copy):
    path = event_file(copy, 9)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["observation"]["exit_code"] = True
    data["observation"]["metadata"]["exit_code"] = "0"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert by_command(read(copy), "git status --short").detail["exit_code"] is None


def test_folder_comes_from_the_observation_else_base_state(copy):
    assert {e.detail["cwd"] for e in shells(read())} == {"/work/repo"}
    for path in (copy / "events").glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["kind"] == "ObservationEvent" and data["tool_name"] == "terminal":
            data["observation"]["metadata"].pop("working_dir")
            path.write_text(json.dumps(data), encoding="utf-8")
    assert {e.detail["cwd"] for e in shells(read(copy))} == {"/work/repo"}
    (copy / "base_state.json").unlink()
    assert {e.detail["cwd"] for e in shells(read(copy))} == {None}


def test_passing_run_and_commit_are_completed_with_exit_0():
    result = read()
    passing = shells(result)[-2]
    commit = shells(result)[-1]
    assert (passing.detail["command"], passing.detail["exit_code"], passing.status) == \
        ("python -m pytest -q", 0, Status.COMPLETED)
    assert commit.detail["command"].startswith("git add -A && git commit")
    assert (commit.detail["exit_code"], commit.status) == (0, Status.COMPLETED)
    assert "3 passed" in passing.detail["output"] and passing.capture is Capture.FULL


def test_a_shell_call_with_no_command_is_kept_with_an_empty_command():
    empty = [e for e in shells(read()) if e.detail["command"] == ""]
    assert len(empty) == 1 and empty[0].detail["exit_code"] is None and empty[0].status is Status.NO_RESULT


def test_edit_has_path_and_the_old_and_new_text():
    edits = [e for e in read().events if e.kind is Kind.EDIT]
    assert len(edits) == 1
    detail = edits[0].detail
    assert (detail["path"], detail["old"], detail["new"], detail["create"]) == \
        ("/work/repo/calc.py", "return a - b", "return a + b", False)
    assert edits[0].status is Status.COMPLETED and edits[0].tool_use_id == "call_7"


def test_create_and_view_and_patch_map_to_edit_and_read_events(copy):
    editor = [
        ("create", {"command": "create", "path": "/work/repo/new.py", "file_text": "x = 1\n"}),
        ("view", {"command": "view", "path": "/work/repo/calc.py"}),
    ]
    for number, (command, action) in enumerate(editor):
        name = f"event-{50 + number:05d}-00000000-0000-4000-8000-0000000009{number:02d}.json"
        (copy / "events" / name).write_text(json.dumps({
            "kind": "ActionEvent", "id": "x", "timestamp": "t", "source": "agent", "tool_name": "file_editor",
            "tool_call_id": f"c{number}", "action": {"kind": "FileEditorAction", **action}}), encoding="utf-8")
    patch = "*** Begin Patch\n*** Add File: a.py\n+1\n*** Update File: b.py\n@@\n-1\n+2\n*** End Patch"
    (copy / "events" / "event-00052-00000000-0000-4000-8000-000000000999.json").write_text(json.dumps({
        "kind": "ActionEvent", "id": "y", "timestamp": "t", "source": "agent", "tool_name": "apply_patch",
        "tool_call_id": "c2", "action": {"kind": "ApplyPatchAction", "patch": patch}}), encoding="utf-8")
    result = read(copy)
    edits = [e for e in result.events if e.kind is Kind.EDIT and e.tool_use_id in ("c0", "c2")]
    assert [(e.detail["path"], e.detail["create"]) for e in edits] == [("/work/repo/new.py", True), ("a.py", False),
                                                                        ("b.py", False)]
    reads = [e for e in result.events if e.kind is Kind.READ]
    assert [e.detail["path_or_pattern"] for e in reads] == ["/work/repo/calc.py"]
    assert all(e.status is Status.NO_RESULT for e in edits + reads)  # no observation was written


def test_user_text_assistant_text_and_the_closing_message():
    events = read().events
    human = [e for e in events if e.kind is Kind.HUMAN]
    assert [e.detail["text"] for e in human] == ["Fix the failing test in calc.py and commit."]
    assert human[0].detail["typed"] is True
    closing = [e for e in events if e.kind is Kind.TEXT][-1]
    assert closing.detail["text"] == "Fixed calc.add and committed; all 3 tests pass."
    assert closing is events[-1]


def test_agent_message_events_are_text_and_user_ones_are_human(copy):
    for number, source in ((60, "agent"), (61, "user")):
        (copy / "events" / f"event-{number:05d}-00000000-0000-4000-8000-0000000008{number}.json").write_text(
            json.dumps({"kind": "MessageEvent", "id": "m", "timestamp": "t", "source": source,
                        "llm_message": {"role": "assistant", "content": [{"type": "text", "text": f"from {source}"}]}}),
            encoding="utf-8")
    tail = read(copy).events[-2:]
    assert [(e.kind, e.detail["text"]) for e in tail] == [(Kind.TEXT, "from agent"), (Kind.HUMAN, "from user")]


def test_unknown_event_kinds_are_counted_and_known_quiet_ones_are_not():
    result = read()
    assert result.unknown_types == {"FutureEvent": 1}  # SystemPromptEvent and ConversationStateUpdateEvent are known


def test_events_follow_the_file_index_not_the_listing_order(copy):
    for index, text in ((100000, "second"), (99999, "first")):  # by name 100000 sorts before 99999; by index it is after
        (copy / "events" / f"event-{index}-00000000-0000-4000-8000-00000000{index}.json").write_text(json.dumps(
            {"kind": "MessageEvent", "id": "m", "timestamp": "t", "source": "user",
             "llm_message": {"role": "user", "content": [{"type": "text", "text": text}]}}), encoding="utf-8")
    assert [e.detail["text"] for e in read(copy).events if e.kind is Kind.HUMAN][-2:] == ["first", "second"]


def test_malformed_event_files_are_reported_not_raised_on(copy):
    event_file(copy, 3).write_text('{"kind": "ObservationEvent", "tool_cal', encoding="utf-8")  # a torn write
    event_file(copy, 5).write_text("[1, 2]", encoding="utf-8")  # JSON that is not an event
    event_file(copy, 11).write_bytes(b"\xff\xfe not text")
    event_file(copy, 13).write_text(json.dumps({"no": "kind"}), encoding="utf-8")
    result = read(copy)
    assert result.read.unreadable_lines == [3, 5, 11, 13]
    gap = next(g for g in result.gaps if g.code == openhands.UNREADABLE)
    assert gap.text.startswith("4 event files could not be read") and gap.affects == ("every",)
    assert shells(result)  # the rest still reads
    torn = by_command(result, "python -m pytest -q")  # its observation (event 3) was torn: the call has no result
    assert torn.status is Status.NO_RESULT and torn.detail["exit_code"] is None


def test_result_without_its_call_is_a_gap_and_a_call_without_a_result_is_no_result(copy):
    event_file(copy, 2).unlink()  # the action of the first command
    result = read(copy)
    assert any(g.code == "openhands_orphan_result" for g in result.gaps)
    assert "python -m pytest -q" not in [e.detail["command"] for e in shells(result)][:1]


def test_files_that_are_not_event_files_are_not_read(copy):
    (copy / "events" / ".eventlog.lock").write_text("", encoding="utf-8")
    (copy / "events" / "notes.json").write_text("{", encoding="utf-8")
    result = read(copy)
    assert result.read.unreadable_lines == []


def test_a_missing_folder_is_refused_with_one_gap_and_no_events(tmp_path):
    result = read(tmp_path / "nothing")
    assert result.events == [] and result.read.refused
    assert [g.code for g in result.gaps] == [openhands.NOT_READ]


def test_a_link_is_not_followed_out_of_the_conversation(tmp_path, copy):
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"kind": "MessageEvent", "source": "user",
                                   "llm_message": {"content": "leaked"}}), encoding="utf-8")
    link = copy / "events" / "event-00070-00000000-0000-4000-8000-000000000777.json"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("no symlinks here")
    result = read(copy)
    assert all(e.detail.get("text") != "leaked" for e in result.events)


def test_the_not_witnessed_gap_is_always_present():
    assert openhands.NOT_WITNESSED in [g.code for g in read().gaps]


def test_invisible_characters_are_removed_and_counted(copy):
    path = event_file(copy, 1)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["llm_message"]["content"][0]["text"] = "fix\u200b it"
    path.write_text(json.dumps(data), encoding="utf-8")
    result = read(copy)
    assert next(e for e in result.events if e.kind is Kind.HUMAN).detail["text"] == "fix it"
    assert result.invisible_removed >= 1
