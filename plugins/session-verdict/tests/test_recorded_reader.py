"""SV-V6b: the reader of a recorded events.jsonl (vendors/recorded.py) turns each line into the events a Claude Code
transcript gives, so later per-vendor readers can judge those sessions.

The payloads are the synthetic ones of test_recorder.py (V0 vendor field names, not captured from a running agent),
written by recorder.record and read back here. Lines written by hand are the same shape the recorder writes."""
import hashlib
import json
import os
import threading
from pathlib import Path

import pytest
from test_recorder import AT, CMD, LABEL, SID, events, hook, repo_at, run, state

from session_verdict import basefile, recorder
from session_verdict.model import Actor, Capture, Kind, Source, Status
from session_verdict.readers import ReaderRefused, agents, load_reader
from session_verdict.vendors import recorded

OTHER_SID = "7b1e5a6f-0000-4000-8000-0000000000e2"
EDIT_KEYS = {"path", "tool", "old", "new", "create", "hunks", "replace_all", "old_starts", "new_starts",
             "recorded_by_hook"}
SHELL_KEYS = {"command", "cwd", "exit_code", "output", "background", "background_task_id", "persisted_path",
              "full_output_available", "exit_evidence", "recorded_by_hook"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME and the state folder in tmp paths; the clock fixed, as in test_recorder.py."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(basefile, "_now", lambda: AT)


def row(**over) -> dict:
    """One valid recorder line of this session: a completed shell call in /work/repo, overridden by over."""
    base = {"schema": 1, "agent": "codex_cli", "n": 1, "at": AT, "event": "post", "session_id": SID,
            "tool": "shell", "tool_id": "tu-1", "command": CMD, "folder": "/work/repo",
            "exit": {"source": "none", "value": None}, "failed": False, "edited": [], "output": "3 passed\n",
            "output_cut": False, "label": LABEL}
    return base | over


def encoded(value) -> bytes:
    """A line as the recorder writes it: ASCII JSON with sorted keys, newline-ended."""
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def write(tmp_path, *lines) -> Path:
    """Write the session's events file with the given rows (dicts) or raw byte lines; returns its path."""
    folder = state(tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "events.jsonl"
    path.write_bytes(b"".join(x if isinstance(x, bytes) else encoded(x) for x in lines))
    return path


def read(path) -> object:
    """The reader's FileEvents for a recorded events file of this session."""
    return recorded.read(path, session_id=SID, agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                         source_name="events.jsonl")


def gap_codes(result) -> list[str]:
    """The codes of the gaps a read gave, in order."""
    return [gap.code for gap in result.gaps]


# ---- round trip: the recorder writes, the reader reads -------------------------------------------------------------

# adapter, the status, exit number, exit evidence and output the reader must give for its post line
ROUND_TRIP = [
    ("codex_cli", Status.COMPLETED, None, "none", "3 passed\n"),
    ("gemini_cli", Status.COMPLETED, None, "none", "3 passed\n"),
    ("junie", Status.COMPLETED, 0, "numeric", "3 passed\n"),
    ("openhands", Status.FAILED, 1, "numeric", "1 failed\n"),
    ("goose", Status.COMPLETED, None, "none", "1 failed\n"),
    ("cursor", Status.COMPLETED, None, "none", "ok\n"),
]


@pytest.mark.parametrize("agent,status,exit_code,evidence,output", ROUND_TRIP)
def test_a_recorded_post_reads_back_as_a_shell_event(tmp_path, agent, status, exit_code, evidence, output):
    cwd = repo_at(tmp_path)
    assert run(["--agent", agent], hook(agent, "post", cwd)) == 0
    result = read(events(tmp_path))
    assert len(result.events) == 1
    event = result.events[0]
    assert event.kind is Kind.SHELL
    assert event.status is status
    assert event.detail["exit_code"] == exit_code
    assert event.detail["exit_evidence"] == evidence
    assert event.detail["command"] == CMD
    assert event.detail["cwd"] == cwd
    assert event.detail["output"] == output
    assert event.detail["recorded_by_hook"] is True
    assert event.source == Source("events.jsonl", 1)
    assert event.session_id == SID and event.name
    assert event.capture is Capture.FULL
    assert result.gaps[-1].code == "recorded_by_hook"


def test_devin_lines_are_never_written_so_there_is_nothing_to_read(tmp_path):
    # devin's adapter names no session id and no folder, so record-event writes nothing for it
    cwd = repo_at(tmp_path)
    assert run(["--agent", "devin"], hook("devin", "post", cwd)) == 0
    assert not events(tmp_path).exists()
    result = read(events(tmp_path))
    assert result.events == []
    assert gap_codes(result) == ["recorded_not_read"]


def test_a_shell_event_keeps_exactly_the_claude_shell_keys_plus_the_evidence(tmp_path):
    write(tmp_path, row())
    event = read(events(tmp_path)).events[0]
    assert set(event.detail) == SHELL_KEYS


# ---- a success flag never becomes exit 0 ---------------------------------------------------------------------------

def test_a_devin_shaped_success_false_line_has_no_exit_number(tmp_path):
    # devin's success flag is false and no exit number is given: the flag says failed, and no number is made up
    write(tmp_path, row(agent="devin", failed=False, exit={"source": "none", "value": None}, tool_id=None, n=1))
    event = read(events(tmp_path)).events[0]
    assert event.detail["exit_code"] is None
    assert event.detail["exit_evidence"] == "none"
    assert event.status is Status.COMPLETED


def test_a_failed_flag_with_no_exit_number_is_failed_and_has_no_number(tmp_path):
    write(tmp_path, row(event="post_failure", failed=True, exit={"source": "none", "value": None}, output="boom"))
    event = read(events(tmp_path)).events[0]
    assert event.status is Status.FAILED
    assert event.detail["exit_code"] is None


def test_an_exit_number_decides_over_the_failed_flag(tmp_path):
    write(tmp_path, row(failed=True, exit={"source": "numeric", "value": 0}))
    event = read(events(tmp_path)).events[0]
    assert event.status is Status.COMPLETED
    assert event.detail["exit_code"] == 0 and event.detail["exit_evidence"] == "numeric"


# ---- pairing -------------------------------------------------------------------------------------------------------

def test_an_unpaired_pre_is_a_call_with_no_result(tmp_path):
    write(tmp_path, row(event="pre", failed=None, output=None, exit={"source": "none", "value": None}))
    result = read(events(tmp_path))
    assert [e.status for e in result.events] == [Status.NO_RESULT]
    assert result.events[0].kind is Kind.SHELL


def test_a_pre_and_a_post_with_the_same_tool_id_are_one_call_judged_by_the_post(tmp_path):
    write(tmp_path, row(event="pre", failed=None, output=None, n=1),
          row(event="post", n=2, exit={"source": "numeric", "value": 0}, failed=False, output="3 passed\n"))
    result = read(events(tmp_path))
    assert len(result.events) == 1
    event = result.events[0]
    assert event.status is Status.COMPLETED
    assert event.detail["exit_code"] == 0
    assert event.source == Source("events.jsonl", 2)


def test_a_post_failure_is_failed(tmp_path):
    write(tmp_path, row(event="pre", failed=None, output=None, n=1),
          row(event="post_failure", n=2, failed=True, exit={"source": "none", "value": None}, output="boom",
              output_cut=True))
    event = read(events(tmp_path)).events[0]
    assert event.status is Status.FAILED
    assert event.capture is Capture.TRUNCATED


def test_a_post_with_no_pre_is_a_call_on_its_own(tmp_path):
    write(tmp_path, row(event="post", tool_id="tu-9"))
    result = read(events(tmp_path))
    assert [e.status for e in result.events] == [Status.COMPLETED]


def test_a_pre_with_a_different_tool_id_is_not_paired(tmp_path):
    write(tmp_path, row(event="pre", tool_id="tu-1", failed=None, output=None, n=1),
          row(event="post", tool_id="tu-2", n=2))
    result = read(events(tmp_path))
    assert sorted(e.status.value for e in result.events) == ["completed", "no_result"]


def test_a_null_id_pre_followed_by_its_post_gives_the_post_alone(tmp_path):
    write(tmp_path, row(event="pre", tool_id=None, failed=None, output=None, n=1),
          row(event="post", tool_id=None, n=2))
    result = read(events(tmp_path))
    assert len(result.events) == 1
    assert result.events[0].status is Status.COMPLETED
    assert result.events[0].source.line == 2


def test_a_null_id_pre_with_no_result_after_it_is_no_result(tmp_path):
    write(tmp_path, row(event="pre", tool_id=None, failed=None, output=None, n=1),
          row(event="post", tool_id=None, command="ls", n=2))
    result = read(events(tmp_path))
    assert [e.status for e in result.events] == [Status.NO_RESULT, Status.COMPLETED]


def test_events_come_in_file_order_and_are_unnumbered(tmp_path):
    write(tmp_path, row(tool_id="tu-1", n=1), row(tool_id="tu-2", n=2, command="ls"))
    result = read(events(tmp_path))
    assert [e.source.line for e in result.events] == [1, 2]
    assert all(e.seq == -1 for e in result.events)
    assert all(e.timestamp == AT and e.actor is Actor.MAIN for e in result.events)


# ---- edits and tool calls ------------------------------------------------------------------------------------------

def test_an_edited_only_call_gives_one_edit_event_per_path(tmp_path):
    write(tmp_path, row(command=None, edited=["src/a.py", "src/b.py"], tool="apply_patch", tool_id=None,
                        output=None))
    result = read(events(tmp_path))
    assert [e.kind for e in result.events] == [Kind.EDIT, Kind.EDIT]
    assert [e.detail["path"] for e in result.events] == ["src/a.py", "src/b.py"]
    for event in result.events:
        assert set(event.detail) == EDIT_KEYS
        assert event.detail["tool"] == "apply_patch" and event.name == "apply_patch"
        assert event.detail["recorded_by_hook"] is True
        assert event.detail["create"] is False and event.detail["hunks"] is None


def test_a_shell_call_with_edited_paths_is_one_shell_event(tmp_path):
    write(tmp_path, row(command="sed -i s/a/b/ src/a.py", edited=["src/a.py"]))
    result = read(events(tmp_path))
    assert [e.kind for e in result.events] == [Kind.SHELL]
    assert result.events[0].detail["edited"] == ["src/a.py"]


def test_a_call_with_neither_command_nor_paths_is_a_tool_event(tmp_path):
    write(tmp_path, row(command=None, edited=[], tool="web_search", output="hits"))
    event = read(events(tmp_path)).events[0]
    assert event.kind is Kind.TOOL
    assert event.detail == {"tool": "web_search", "output": "hits", "recorded_by_hook": True}
    assert event.name == "web_search"


def test_a_shell_event_without_edits_has_no_edited_key(tmp_path):
    write(tmp_path, row())
    assert "edited" not in read(events(tmp_path)).events[0].detail


# ---- bad lines are skipped and counted, never raised on ------------------------------------------------------------

def test_bad_lines_are_skipped_counted_and_give_a_gap(tmp_path):
    good = row(tool_id="tu-7")
    write(tmp_path, good, b"not json\n", b"[1, 2]\n", row(session_id=OTHER_SID), row(schema=2),
          row(n="1"), row(exit={"source": "numeric", "value": True}), row(edited=[1]), row(event="during"),
          good | {"tool_id": "tu-8"})
    result = read(events(tmp_path))
    assert len(result.events) == 2
    assert result.read.unreadable_lines == [2, 3, 4, 5, 6, 7, 8, 9]
    assert gap_codes(result) == ["recorded_lines_unreadable", "recorded_by_hook"]
    unreadable = result.gaps[0]
    assert unreadable.affects == ("every",) and unreadable.next_step is None and unreadable.subject is None
    assert "8 recorded lines" in unreadable.text


def test_blank_lines_are_skipped_and_not_counted(tmp_path):
    write(tmp_path, row(), b"\n", b"   \n")
    result = read(events(tmp_path))
    assert result.read.unreadable_lines == []
    assert gap_codes(result) == ["recorded_by_hook"]


def test_an_unterminated_last_line_that_does_not_parse_is_held_not_counted(tmp_path):
    write(tmp_path, row(), b'{"schema": 1')
    result = read(events(tmp_path))
    assert len(result.events) == 1
    assert result.read.held_last_line is True
    assert result.read.unreadable_lines == []


def test_the_recorded_by_hook_gap_is_always_present_with_its_exact_text(tmp_path):
    write(tmp_path, row())
    result = read(events(tmp_path))
    last = result.gaps[-1]
    assert last.code == "recorded_by_hook"
    assert last.text == ("These events were recorded by the agent's own hook, not read independently: the agent's "
                          "shell could change the file.")
    assert last.affects == () and last.next_step is None and last.subject is None


def test_the_read_result_carries_the_hash_of_the_bytes_read(tmp_path):
    path = write(tmp_path, row())
    assert read(path).read.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_invisible_characters_are_dropped_and_counted(tmp_path):
    write(tmp_path, row(output="3\u200b passed\n"))
    result = read(events(tmp_path))
    assert result.events[0].detail["output"] == "3 passed\n"
    assert result.invisible_removed == 1


# ---- refusals: no events, one gap, no exception --------------------------------------------------------------------

def refused(result) -> None:
    """Assert the refusal shape: no events, the not-read gap only."""
    assert result.events == []
    assert gap_codes(result) == ["recorded_not_read"]
    assert result.read.refused


def test_a_symlink_is_refused(tmp_path):
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(encoded(row()))
    state(tmp_path).mkdir(parents=True)
    try:
        os.symlink(outside, state(tmp_path) / "events.jsonl")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"no symlinks here ({exc})")
    result = read(state(tmp_path) / "events.jsonl")
    refused(result)
    assert "link" in result.read.refused


def test_a_folder_is_refused(tmp_path):
    (state(tmp_path) / "events.jsonl").mkdir(parents=True)
    refused(read(state(tmp_path) / "events.jsonl"))


def test_a_missing_file_is_refused(tmp_path):
    refused(read(tmp_path / "nowhere" / "events.jsonl"))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Windows has no FIFOs (os.mkfifo)")
def test_a_fifo_is_refused_without_waiting_on_it(tmp_path):
    state(tmp_path).mkdir(parents=True)
    fifo = state(tmp_path) / "events.jsonl"
    os.mkfifo(fifo)
    box = {}

    def go():
        box["result"] = read(fifo)

    worker = threading.Thread(target=go, daemon=True)
    worker.start()
    worker.join(20)
    assert "result" in box, "the reader blocked on a FIFO"
    refused(box["result"])


def test_a_file_over_the_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "CAP", 40)
    path = write(tmp_path, row())
    assert path.stat().st_size > 40
    result = read(path)
    refused(result)
    assert "40 bytes" in result.read.refused


def test_a_file_at_the_cap_is_read(tmp_path, monkeypatch):
    path = write(tmp_path, row())
    monkeypatch.setattr(recorder, "CAP", path.stat().st_size)
    assert len(read(path).events) == 1


def test_the_cap_is_the_one_in_the_limits_file():
    assert recorder.CAP == json.loads((Path(recorder.__file__).parent / "data" / "limits.json")
                                      .read_text(encoding="utf-8"))["record_event_max_bytes"]


# ---- the reader is not an agent ------------------------------------------------------------------------------------

def test_recorded_is_not_an_allow_listed_agent():
    assert "recorded" not in agents()


def test_load_reader_still_refuses_recorded():
    with pytest.raises(ReaderRefused):
        load_reader("recorded")
