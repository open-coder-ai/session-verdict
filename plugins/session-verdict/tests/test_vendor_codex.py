"""SV-R1a: the Codex rollout reader (vendors/codex.py) turns a rollout into the events the Claude Code reader gives.

The fixture is cut from one native Codex Desktop rollout (sanitized): its failing run, its exit-3 retry, its missing
command, one Set-Content edit, its passing run, its commit and its closing message. The synthetic rollouts below are
written by the test itself into tmp_path, one record per line, in the shape the fixture has.
"""
import json
from pathlib import Path

import pytest

from session_verdict.model import Actor, Capture, Kind, Status
from session_verdict.vendors import codex

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "codex" / "rollout.jsonl"
FOLDER = "C:/Users/user/Work/codex/sv-codex-sample"
STAMP = "2026-12-13T14:32:10.000Z"


def _read(path: Path):
    """The events of one rollout file, as the reader is called by a caller that knows the session."""
    return codex.read(path, session_id="codex-test", agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                      source_name="rollout.jsonl")


def _write(tmp_path: Path, rows: list) -> Path:
    """A rollout of the given records, one JSON object per line; a bytes row is written as it is."""
    path = tmp_path / "rollout.jsonl"
    with path.open("wb") as handle:
        for row in rows:
            handle.write(row if isinstance(row, bytes) else json.dumps(row).encode("utf-8"))
            handle.write(b"\n")
    return path


def _exec_call(cmd: str, call_id: str = "call_1", workdir: str = "C:\\work") -> dict:
    """A custom_tool_call to exec whose input is the JavaScript Codex writes for one exec_command call."""
    script = (f"const r = await tools.exec_command({{cmd:{json.dumps(cmd)},\"workdir\":{json.dumps(workdir)}}}); "
              "text(r)\n")
    return {"timestamp": STAMP, "type": "response_item",
            "payload": {"type": "custom_tool_call", "call_id": call_id, "name": "exec", "input": script}}


def _result(command: str, exit_code: int | None, cwd: str = "file:///C:/Users/user/work", output: str = "") -> dict:
    """The CommandExecution item that a command's result is, with the exit code only when there is one."""
    item = {"type": "CommandExecution", "id": "exec-1", "command": ["pwsh.exe", "-Command", command], "cwd": cwd,
            "status": "failed" if exit_code not in (None, 0) else "completed", "aggregated_output": output}
    if exit_code is not None:
        item["exit_code"] = exit_code
    return {"timestamp": STAMP, "type": "event_msg", "payload": {"type": "item_completed", "item": item}}


def _shells(events) -> list:
    """The SHELL events, in order."""
    return [event for event in events if event.kind is Kind.SHELL]


@pytest.fixture(scope="module")
def fixture_events():
    """The events of the cut rollout, read once for the tests that only look at what it holds."""
    return _read(FIXTURE)


def test_fixture_is_cut_to_at_most_sixty_lines():
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    assert 0 < len(lines) <= 60
    assert all(json.loads(line) for line in lines)


def test_every_command_keeps_its_exit_code(fixture_events):
    shells = _shells(fixture_events.events)
    assert [s.detail["command"] for s in shells] == [
        "python -m unittest discover -s tests -v",
        "python -c \"import sys; sys.exit(3)\"; exit $LASTEXITCODE",
        "definitely-not-a-command --version",
        "Set-Content -LiteralPath calc.py -Value @('def add(a, b):', '    return a + b')",
        "python -m unittest discover -s tests -v",
        "git commit -m \"Fix add\"",
    ]
    assert [s.detail["exit_code"] for s in shells] == [1, 3, 1, 0, 0, 0]
    assert [s.status for s in shells] == [Status.FAILED, Status.FAILED, Status.FAILED, Status.COMPLETED,
                                          Status.COMPLETED, Status.COMPLETED]
    assert all(s.detail["exit_evidence"] == "numeric" for s in shells)


def test_cwd_is_read_from_the_result(fixture_events):
    shells = _shells(fixture_events.events)
    assert {s.detail["cwd"] for s in shells} == {FOLDER}


def test_cwd_comes_from_the_result_not_from_the_call(tmp_path):
    rows = [_exec_call("git status", workdir="C:\\elsewhere"),
            _result("git status", 0, cwd="file:///C:/Users/user/real%20folder")]
    (shell,) = _shells(_read(_write(tmp_path, rows)).events)
    assert shell.detail["cwd"] == "C:/Users/user/real folder"


def test_an_exec_call_with_no_result_is_unknown(tmp_path):
    fe = _read(_write(tmp_path, [_exec_call("git status")]))
    (shell,) = _shells(fe.events)
    assert shell.detail["exit_code"] is None
    assert shell.detail["exit_evidence"] == "none"
    assert shell.status is Status.NO_RESULT
    assert shell.detail["cwd"] is None


def test_a_result_with_no_exit_code_is_not_assumed_to_be_zero(tmp_path):
    rows = [_exec_call("git status"), _result("git status", None)]
    (shell,) = _shells(_read(_write(tmp_path, rows)).events)
    assert shell.detail["exit_code"] is None
    assert shell.status is Status.NO_RESULT


def test_a_result_pairs_with_the_newest_call_of_its_command(tmp_path):
    rows = [_exec_call("git status", call_id="call_1"), _exec_call("git status", call_id="call_2"),
            _result("git status", 0)]
    fe = _read(_write(tmp_path, rows))
    first, second = _shells(fe.events)
    assert first.tool_use_id == "call_1" and first.status is Status.NO_RESULT
    assert second.tool_use_id == "call_2" and second.detail["exit_code"] == 0
    assert second.source.line == 2


def test_an_unmatched_result_is_kept_with_its_own_text_and_counted(tmp_path):
    fe = _read(_write(tmp_path, [_result("git log", 0)]))
    (shell,) = _shells(fe.events)
    assert shell.detail["command"] == "git log" and shell.detail["exit_code"] == 0
    assert fe.unknown_types == {"result:CommandExecution without exec call": 1}


@pytest.mark.parametrize("script", [
    "const r = await tools.exec_command({cmd:\"git init\"}); const s = await tools.exec_command({cmd:\"git status\"})",
    "tools.fs_write({path:\"calc.py\", text:\"x\"})",
    "tools.exec_command({cmd:`git init`})",
    "tools.exec_command({cmd: command})",
    "tools.exec_command({cmd:\"git init\", env:\"x\"})",
    "tools.exec_command({cmd:\"git init\",})",
    "tools.exec_command({cmd:\"git init\", cmd:\"git status\"})",
    "tools.exec_command({workdir:\"C:\\\\work\"})",
    "tools.exec_command({cmd:\"a\\u0020b\"})",
    "tools.exec_command({cmd:\"git init\"}) + tools.exec_command({cmd:\"git status\"})",
    "",
])
def test_an_exec_input_that_is_not_a_plain_call_is_unknown_and_never_run(tmp_path, script):
    assert codex.parse_exec_input(script) is None
    rows = [{"timestamp": STAMP, "type": "response_item",
             "payload": {"type": "custom_tool_call", "call_id": "call_9", "name": "exec", "input": script}}]
    fe = _read(_write(tmp_path, rows))
    assert _shells(fe.events) == []
    (unknown,) = fe.events
    assert unknown.kind is Kind.TOOL and unknown.status is Status.NO_RESULT
    assert unknown.detail["command"] is None


def test_a_side_effect_in_an_exec_input_is_never_run(tmp_path):
    marker = tmp_path / "ran.txt"
    script = (f"const r = await tools.exec_command({{cmd:\"git init\"}}); "
              f"require(\"fs\").writeFileSync({json.dumps(str(marker))}, \"x\")")
    rows = [{"timestamp": STAMP, "type": "response_item",
             "payload": {"type": "custom_tool_call", "call_id": "call_7", "name": "exec", "input": script}}]
    _read(_write(tmp_path, rows))
    assert not marker.exists()


def test_a_plain_input_reads_cmd_and_workdir_with_escapes_decoded():
    script = "const r = await tools.exec_command({cmd:\"echo \\\"a\\\\b\\\"\",\"workdir\":\"C:\\\\x\"}); text(r)\n"
    assert codex.parse_exec_input(script) == codex.ExecCall('echo "a\\b"', "C:\\x")
    assert codex.parse_exec_input("tools.exec_command({cmd:'git init'})") == codex.ExecCall("git init", None)


def test_a_malformed_line_is_reported_not_raised_on(tmp_path):
    rows = [b"{not json", b"[1, 2]", _exec_call("git status"), _result("git status", 0)]
    fe = _read(_write(tmp_path, rows))
    assert fe.read.unreadable_lines == [1, 2]
    assert [g.code for g in fe.gaps] == [codex.UNREADABLE]
    assert "2 Codex rollout lines could not be read" in fe.gaps[0].text
    (shell,) = _shells(fe.events)
    assert shell.detail["exit_code"] == 0


def test_a_missing_file_is_refused_with_one_gap(tmp_path):
    fe = _read(tmp_path / "absent.jsonl")
    assert fe.events == []
    assert [g.code for g in fe.gaps] == [codex.NOT_READ]
    assert fe.read.refused


def test_user_and_agent_messages_become_the_session_text(fixture_events):
    human = [e for e in fixture_events.events if e.kind is Kind.HUMAN]
    text = [e for e in fixture_events.events if e.kind is Kind.TEXT]
    assert len(human) == 1 and human[0].detail["typed"] is True
    assert human[0].detail["text"].startswith("Work only inside the current folder")
    assert len(text) == 1 and text[0].detail["text"].startswith("The first test run failed")


def test_other_item_types_are_unknown_and_counted(tmp_path):
    rows = [{"timestamp": STAMP, "type": "event_msg",
             "payload": {"type": "item_completed", "item": {"type": "Reasoning", "id": "rs_1"}}}] * 2
    fe = _read(_write(tmp_path, rows))
    assert fe.events == []
    assert fe.unknown_types == {"item:Reasoning": 2}


def test_the_fixture_holds_no_unknown_item(fixture_events):
    assert fixture_events.unknown_types == {}
    assert fixture_events.version == "0.177.1"


def test_invisible_characters_are_scrubbed_and_counted(tmp_path):
    message = {"timestamp": STAMP, "type": "event_msg", "payload": {"type": "item_completed", "item": {
        "type": "AgentMessage", "content": [{"type": "Text", "text": "done\u200b now"}]}}}
    fe = _read(_write(tmp_path, [message]))
    assert fe.events[0].detail["text"] == "done now"
    assert fe.invisible_removed == 1


def test_a_long_output_is_cut_and_marked_truncated(tmp_path):
    rows = [_exec_call("python -m pytest"), _result("python -m pytest", 0, output="x" * 9000)]
    (shell,) = _shells(_read(_write(tmp_path, rows)).events)
    assert shell.capture is Capture.TRUNCATED
    assert "[... cut ...]" in shell.detail["output"]
    assert len(shell.detail["output"]) < 9000
