"""The Antigravity transcript reader: both shapes, pairing by order and by task id, exit codes, and unreadable lines."""
import json
from pathlib import Path

from session_verdict import antigravity
from session_verdict.model import Actor, Kind, Status

FIXTURES = Path(__file__).parent / "fixtures" / "antigravity"
ENCODED = FIXTURES / "antigravity-transcript.jsonl"  # args values are JSON-encoded strings
NATIVE = FIXTURES / "antigravity-transcript_full.jsonl"  # args values are native
BACKGROUND_TASK = "00000000-0000-4000-8000-000000000001/task-10"
TEST_RUN = "python -m unittest discover -s tests -v"


def _read(path: Path, name: str = "transcript.jsonl"):
    """The reader's result for one transcript, as the session of a main agent."""
    return antigravity.read(path, session_id="sess", agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                            source_name=name)


def _step(index: int, kind: str, **fields) -> dict:
    """One step line with the fields every step has, plus the given ones."""
    base = {"step_index": index, "source": "MODEL", "type": kind, "status": "DONE",
            "created_at": "2026-12-13T14:40:00Z"}
    base.update(fields)
    return base


def _write(path: Path, steps: list) -> Path:
    """A transcript of the given steps, one JSON line each; a string is written as it is (a malformed line)."""
    lines = [step if isinstance(step, str) else json.dumps(step) for step in steps]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _shell(result, command: str):
    """The one shell event of a command in a read result."""
    found = [e for e in result.events if e.kind is Kind.SHELL and e.detail["command"] == command]
    assert len(found) == 1, command
    return found[0]


def test_both_shapes_give_the_same_items():
    encoded, native = _read(ENCODED), _read(NATIVE)
    assert encoded.events == native.events
    assert encoded.unknown_types == native.unknown_types == {}
    assert [g.code for g in encoded.gaps] == [g.code for g in native.gaps] == []


def test_the_sample_gives_eleven_calls_and_two_text_events():
    result = _read(ENCODED)
    assert [e.kind for e in result.events].count(Kind.HUMAN) == 1
    assert [e.kind for e in result.events].count(Kind.TEXT) == 1
    assert len(result.events) == 13  # 11 tool calls, the user's input and the final reply


def test_the_failing_test_run_is_one_and_the_passing_one_is_zero():
    runs = [e for e in _read(ENCODED).events if e.kind is Kind.SHELL and e.detail["command"] == TEST_RUN]
    assert [e.detail["exit_code"] for e in runs] == [1, 0]
    assert [e.status for e in runs] == [Status.FAILED, Status.COMPLETED]
    assert [e.source.line for e in runs] == [8, 18]  # each judged by its own result line


def test_pairing_by_order_within_a_planner_step_and_exit_from_the_text():
    result = _read(ENCODED)
    exit_three = _shell(result, "python -c \"import sys; sys.exit(3)\"")
    assert exit_three.detail["exit_code"] == 1  # the recorded text says 1; the code 3 is not in it
    assert exit_three.detail["exit_evidence"] == "derived"  # read from the result text
    assert exit_three.source.line == 10  # the result that follows the planner step's first call


def test_background_missing_command_takes_exit_one_from_its_system_message():
    event = _shell(_read(ENCODED), "definitely-not-a-command --version")
    assert event.detail["background"] is True
    assert event.detail["background_task_id"] == BACKGROUND_TASK
    assert event.detail["exit_code"] == 1
    assert event.status is Status.FAILED
    assert "CommandNotFoundException" in event.detail["output"]
    assert event.source.line == 14  # the SYSTEM_MESSAGE that names the task, not the RUNNING step


def test_edits_and_reads_keep_the_path_and_the_text():
    result = _read(ENCODED)
    writes = [e for e in result.events if e.kind is Kind.EDIT and e.detail["create"]]
    assert len(writes) == 3 and all(e.status is Status.COMPLETED for e in writes)
    assert writes[0].detail["path"].endswith("calc.py") and writes[0].detail["new"].startswith("def add")
    replaced = [e for e in result.events if e.kind is Kind.EDIT and not e.detail["create"]]
    assert len(replaced) == 1
    assert replaced[0].detail["old"] == "    return a - b" and replaced[0].detail["new"] == "    return a + b"
    reads = [e for e in result.events if e.kind is Kind.READ]
    assert [e.detail["path_or_pattern"].endswith("calc.py") for e in reads] == [True]


def test_user_input_and_the_final_reply_are_the_session_text():
    events = _read(ENCODED).events
    assert events[0].kind is Kind.HUMAN and events[0].detail["text"].startswith("<USER_REQUEST>")
    assert events[-1].kind is Kind.TEXT and events[-1].detail["text"].startswith("### Step 4")


def test_a_call_with_no_result_is_unknown(tmp_path):
    path = _write(tmp_path / "t.jsonl", [
        _step(0, "USER_INPUT", content="Run it."),
        _step(1, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "make"}}]),
        _step(2, "PLANNER_RESPONSE", content="Done."),
    ])
    result = _read(path)
    event = _shell(result, "make")
    assert event.status is Status.NO_RESULT
    assert event.detail["exit_code"] is None
    assert event.detail["exit_evidence"] == "unknown"
    assert [g.code for g in result.gaps] == [antigravity.UNPAIRED]


def test_a_malformed_line_is_reported_not_raised_on(tmp_path):
    path = _write(tmp_path / "t.jsonl", [
        _step(0, "USER_INPUT", content="Hello."),
        "not json at all",
        "[1, 2]",
        {"step_index": 3, "type": "GENERIC", "status": "DONE", "content": "x"},
        _step(4, "PLANNER_RESPONSE", content="Bye."),
    ])
    result = _read(path)
    assert [e.kind for e in result.events] == [Kind.HUMAN, Kind.TEXT]
    gap = [g for g in result.gaps if g.code == antigravity.UNREADABLE]
    assert len(gap) == 1 and gap[0].text.startswith("3 lines could not be read")


def test_a_tool_no_table_names_and_an_orphan_result_are_counted_unknown(tmp_path):
    path = _write(tmp_path / "t.jsonl", [
        _step(0, "PLANNER_RESPONSE", tool_calls=[{"name": "web_search", "args": {"query": "x"}}]),
        _step(1, "GENERIC", content="Found nothing."),
        _step(2, "GENERIC", content="Orphan result."),
        _step(3, "PLANNER_RESPONSE", content="Last."),
    ])
    result = _read(path)
    assert result.unknown_types == {"tool web_search": 1, "GENERIC": 1}
    assert [e.kind for e in result.events] == [Kind.TEXT]
