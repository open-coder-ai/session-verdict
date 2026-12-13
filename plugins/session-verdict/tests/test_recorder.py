"""SV-V6a: `record-event` appends one line per tool event from another agent's hook to the session's events.jsonl.

Every payload below is SYNTHETIC: written from the field names in the vendor records (V0 codex and gemini, V0c junie,
V0d openhands and goose, V0e devin and cursor), not captured from a running agent. Nothing here is witnessed; each
line the recorder writes is labelled "recorded by the hook, not independent"."""
import io
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from gitfix import make_repo

from session_verdict import basefile, recorder
from session_verdict.cli import main

WHEN = "2026-12-01T09:00:00Z"
AT = "2026-12-12T10:00:00Z"
SID = "7b1e5a6f-0000-4000-8000-0000000000e1"
CMD = "pytest -q"
LABEL = "recorded by the hook, not independent"
KEYS = {"schema", "agent", "n", "at", "event", "session_id", "tool", "tool_id", "command", "folder", "exit", "failed",
        "edited", "output", "output_cut", "label"}
# the event-name field and the value each vendor uses for pre, post and post_failure events (V0 records)
EVENTS = {
    "codex_cli": ("hook_event_name", {"pre": "PreToolUse", "post": "PostToolUse"}),
    "gemini_cli": ("hook_event_name", {"pre": "BeforeTool", "post": "AfterTool"}),
    "junie": ("hook_event_name", {"pre": "PreToolUse", "post": "PostToolUse"}),
    "openhands": ("event_type", {"pre": "PreToolUse", "post": "PostToolUse"}),
    "devin": ("hook_event_name", {"pre": "PreToolUse", "post": "PostToolUse"}),
    "goose": ("event", {"pre": "PreToolUse", "post": "PostToolUse", "post_failure": "PostToolUseFailure"}),
    "cursor": ("hook_event_name", {"pre": "preToolUse", "post": "postToolUse", "post_failure": "postToolUseFailure"}),
}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME and the state folder in tmp paths; the clock fixed."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(basefile, "_now", lambda: AT)


def state(tmp_path, sid=SID) -> Path:
    """The session's state folder."""
    return tmp_path / "state" / "session-verdict" / sid


def events(tmp_path) -> Path:
    """The session's events file."""
    return state(tmp_path) / "events.jsonl"


def repo_at(tmp_path) -> str:
    """A real git repo with one commit; its path as a string."""
    repo = tmp_path / "repo"
    make_repo(repo, {"README.md": "x\n"}, when=WHEN)
    return str(repo)


def hook(agent: str, kind: str, cwd: str) -> dict:
    """A synthetic tool-event payload for agent and kind (pre, post or post_failure), its folder at cwd."""
    field, names = EVENTS[agent]
    done = kind != "pre"
    inp = {"command": CMD, "path": "src/a.py"}
    body = {field: names[kind]}
    if agent == "codex_cli":
        inp["workdir"] = cwd
        body |= {"session_id": SID, "turn_id": "turn-1", "tool_name": "shell", "tool_use_id": "tu-1",
                 "tool_input": inp, "cwd": cwd}
        if done:
            body["tool_response"] = "3 passed\n"
    elif agent == "gemini_cli":
        inp["dir_path"] = cwd
        body |= {"session_id": SID, "tool_name": "run_shell_command", "timestamp": AT, "tool_input": inp, "cwd": cwd}
        if done:
            body["tool_response"] = "3 passed\n"
    elif agent == "junie":
        body |= {"session_id": SID, "tool_use_id": "tu-1", "duration_ms": 12, "tool_name": "shell",
                 "tool_input": inp, "cwd": cwd}
        if done:
            body["tool_response"] = {"exit_code": 0, "output": "3 passed\n"}
    elif agent == "openhands":
        body |= {"session_id": SID, "working_dir": cwd, "tool_name": "terminal", "tool_input": inp}
        if done:
            body["tool_response"] = {"exit_code": 1, "content": "1 failed\n", "metadata": {"working_dir": cwd}}
    elif agent == "goose":
        body |= {"session_id": SID, "tool_call_id": "tc-1", "tool_name": "shell", "tool_input": inp,
                 "working_dir": cwd}
        if done:
            body["tool_output"] = "1 failed\n"
    elif agent == "devin":
        # devin's table has no session id and no folder: its events are not written (see the open questions)
        body |= {"tool_name": "exec", "tool_input": inp, "tool_response": {"success": True, "output": "ok\n"}}
    elif agent == "cursor":
        body |= {"conversation_id": SID, "tool_use_id": "tu-1", "tool_name": "Shell", "duration": 5,
                 "tool_input": inp, "cwd": cwd, "tool_output": "ok\n" if done else ""}
        if kind == "post_failure":
            body["error_message"] = "exit 2"
    return body


def raw_line(payload: dict) -> bytes:
    """The payload as the hook writes it on stdin."""
    return json.dumps(payload).encode("utf-8")


def run(argv, payload) -> int:
    """Run recorder.run with the payload on a byte stream, as the hook would feed it."""
    data = payload if isinstance(payload, bytes) else raw_line(payload)
    return recorder.run(argv, stream=io.BytesIO(data))


def lines(tmp_path) -> list[dict]:
    """The events file's lines, parsed; [] when there is no file."""
    path = events(tmp_path)
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


# ---- one line per event, per adapter ----------------------------------------------------------------------------------

CASES = [("codex_cli", "post"), ("codex_cli", "pre"), ("gemini_cli", "post"), ("gemini_cli", "pre"),
         ("junie", "post"), ("junie", "pre"), ("openhands", "post"), ("openhands", "pre"),
         ("goose", "post"), ("goose", "post_failure"), ("goose", "pre"),
         ("cursor", "post"), ("cursor", "post_failure"), ("cursor", "pre")]


@pytest.mark.parametrize("agent,kind", CASES)
def test_each_vendor_event_writes_exactly_one_line(tmp_path, agent, kind):
    cwd = repo_at(tmp_path)
    assert run(["--agent", agent], hook(agent, kind, cwd)) == 0
    [line] = lines(tmp_path)
    assert set(line) == KEYS
    assert (line["schema"], line["agent"], line["n"], line["at"], line["event"]) == (1, agent, 1, AT, kind)
    assert (line["session_id"], line["command"], line["folder"], line["label"]) == (SID, CMD, cwd, LABEL)
    assert line["edited"] == ["src/a.py"]


def test_the_failure_and_flag_rules_per_vendor(tmp_path):
    cwd = repo_at(tmp_path)
    run(["--agent", "goose"], hook("goose", "post_failure", cwd))
    run(["--agent", "goose"], hook("goose", "pre", cwd))
    run(["--agent", "cursor"], hook("cursor", "post", cwd))
    got = lines(tmp_path)
    assert [(x["event"], x["failed"]) for x in got] == [("post_failure", True), ("pre", None), ("post", False)]
    assert [x["output"] for x in got] == ["1 failed\n", None, "ok\n"]


def test_an_adapter_is_chosen_without_the_agent_flag(tmp_path):
    cwd = repo_at(tmp_path)
    assert run([], hook("codex_cli", "post", cwd)) == 0
    [line] = lines(tmp_path)
    assert line["agent"] == "codex_cli"
    assert line["tool"] == "shell" and line["tool_id"] == "tu-1" and line["output"] == "3 passed\n"


def test_an_openhands_exit_code_is_numeric_and_the_output_is_its_content(tmp_path):
    cwd = repo_at(tmp_path)
    run(["--agent", "openhands"], hook("openhands", "post", cwd))
    [line] = lines(tmp_path)
    assert line["exit"] == {"value": 1, "source": "numeric"}
    assert line["output"] == "1 failed\n" and line["output_cut"] is False and line["failed"] is False


# ---- success flags and exit evidence ----------------------------------------------------------------------------------

def mapped(agent: str, raw: dict) -> dict:
    """The line the recorder builds for raw as an event of agent (post), without touching the state folder."""
    spec = recorder._tool_adapters()[agent]
    kind = recorder._event(spec, raw)
    return json.loads(recorder._event_line(1, agent, kind, SID, spec, raw, "/x").decode("ascii"))


def test_a_devin_success_flag_is_never_exit_zero():
    raw = hook("devin", "post", "/x")
    line = mapped("devin", raw)
    assert line["exit"] == {"value": None, "source": "none"}
    assert line["failed"] is False


def test_a_devin_success_false_is_a_failure_with_no_exit_number():
    raw = hook("devin", "post", "/x")
    raw["tool_response"] = {"success": False, "error": "boom"}
    line = mapped("devin", raw)
    assert line["exit"] == {"value": None, "source": "none"}
    assert line["failed"] is True and line["output"] == "boom"


def test_a_boolean_exit_code_is_not_a_number(tmp_path):
    cwd = repo_at(tmp_path)
    payload = hook("junie", "post", cwd)
    payload["tool_response"] = {"exit_code": True, "output": "ok\n"}
    run(["--agent", "junie"], payload)
    assert lines(tmp_path)[0]["exit"] == {"value": None, "source": "none"}
    payload["tool_response"] = {"exit_code": False, "output": "ok\n"}
    run(["--agent", "junie"], payload)
    assert lines(tmp_path)[1]["exit"] == {"value": None, "source": "none"}


# ---- nothing is written when the payload or the folder does not fit ---------------------------------------------------

def test_no_adapter_writes_nothing(tmp_path):
    cwd = repo_at(tmp_path)
    run([], {"session_id": SID, "hook_event_name": "PostToolUse", "cwd": cwd})
    assert not events(tmp_path).exists()


def test_two_adapters_that_both_fit_write_nothing(tmp_path):
    cwd = repo_at(tmp_path)
    # junie fits (hook_event_name, session_id, tool_use_id, duration_ms); gemini fits too (tool_name, timestamp, no turn_id)
    payload = {"hook_event_name": "PostToolUse", "session_id": SID, "tool_use_id": "tu-1", "duration_ms": 1,
               "tool_name": "shell", "timestamp": AT, "tool_input": {"command": CMD}, "cwd": cwd,
               "tool_response": {"exit_code": 0, "output": "ok"}}
    run([], payload)
    assert not events(tmp_path).exists()


def test_the_wrong_agent_writes_nothing(tmp_path):
    cwd = repo_at(tmp_path)
    run(["--agent", "gemini_cli"], hook("codex_cli", "post", cwd))
    assert not events(tmp_path).exists()


def test_an_unknown_agent_or_argument_writes_nothing(tmp_path):
    cwd = repo_at(tmp_path)
    assert run(["--agent", "nobody"], hook("codex_cli", "post", cwd)) == 0
    assert run(["--agent=codex_cli"], hook("codex_cli", "post", cwd)) == 0
    assert run(["--bogus"], hook("codex_cli", "post", cwd)) == 0
    assert not events(tmp_path).exists()


def test_no_session_id_writes_nothing(tmp_path):
    cwd = repo_at(tmp_path)
    payload = hook("codex_cli", "post", cwd)
    del payload["session_id"]
    run([], payload)
    assert not events(tmp_path).exists()


@pytest.mark.parametrize("bad", ["../escape", "a/b", "", "x" * 300])
def test_an_invalid_session_id_writes_nothing(tmp_path, bad):
    cwd = repo_at(tmp_path)
    payload = hook("codex_cli", "post", cwd)
    payload["session_id"] = bad
    run([], payload)
    assert not (tmp_path / "state").exists() or not any((tmp_path / "state").rglob("events.jsonl"))


def test_a_folder_that_is_missing_writes_nothing(tmp_path):
    payload = hook("codex_cli", "post", str(tmp_path / "gone"))
    run([], payload)
    assert not (tmp_path / "state").exists() or not any((tmp_path / "state").rglob("events.jsonl"))


def test_an_unknown_event_value_writes_nothing(tmp_path):
    cwd = repo_at(tmp_path)
    payload = hook("codex_cli", "post", cwd)
    payload["hook_event_name"] = "Stop"
    run([], payload)
    assert not events(tmp_path).exists()


def test_devin_is_not_written_because_its_table_has_no_session_or_folder(tmp_path):
    cwd = repo_at(tmp_path)
    run(["--agent", "devin"], hook("devin", "post", cwd))
    assert not (tmp_path / "state").exists() or not any((tmp_path / "state").rglob("events.jsonl"))


# ---- output and file caps ---------------------------------------------------------------------------------------------

def test_output_over_4000_characters_is_cut_and_marked(tmp_path):
    cwd = repo_at(tmp_path)
    payload = hook("codex_cli", "post", cwd)
    payload["tool_response"] = "x" * 5000
    run([], payload)
    [line] = lines(tmp_path)
    assert len(line["output"]) == 4000 and line["output_cut"] is True


def test_output_of_exactly_4000_characters_is_not_cut(tmp_path):
    cwd = repo_at(tmp_path)
    payload = hook("codex_cli", "post", cwd)
    payload["tool_response"] = "x" * 4000
    run([], payload)
    [line] = lines(tmp_path)
    assert len(line["output"]) == 4000 and line["output_cut"] is False


def test_a_tool_response_object_is_never_written_whole(tmp_path):
    cwd = repo_at(tmp_path)
    payload = hook("codex_cli", "post", cwd)
    payload["tool_response"] = {"secret": "do-not-write", "output": "ok"}
    run([], payload)
    [line] = lines(tmp_path)
    assert line["output"] is None and "do-not-write" not in events(tmp_path).read_text()


def test_nothing_is_appended_past_the_file_cap(tmp_path, monkeypatch):
    cwd = repo_at(tmp_path)
    run([], hook("codex_cli", "post", cwd))
    size = events(tmp_path).stat().st_size
    monkeypatch.setattr(recorder, "CAP", size + 5)
    run([], hook("codex_cli", "post", cwd))
    assert events(tmp_path).stat().st_size == size


def test_the_cap_is_in_the_limits_file():
    limits = json.loads(Path(recorder.__file__).with_name("data").joinpath("limits.json").read_text())
    assert limits["record_event_max_bytes"] == recorder.CAP == 5242880


def test_the_recorder_counts_the_lines_already_there(tmp_path):
    cwd = repo_at(tmp_path)
    for _ in range(3):
        run([], hook("codex_cli", "post", cwd))
    assert [x["n"] for x in lines(tmp_path)] == [1, 2, 3]


# ---- the target must be the user's plain file -------------------------------------------------------------------------

def make_state(tmp_path) -> Path:
    """The state folder, made as the recorder would make it."""
    state(tmp_path).mkdir(parents=True)
    return state(tmp_path)


def test_a_symlink_target_is_not_followed(tmp_path):
    cwd = repo_at(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched\n")
    os.symlink(outside, make_state(tmp_path) / "events.jsonl")
    assert run([], hook("codex_cli", "post", cwd)) == 0
    assert outside.read_text() == "untouched\n"


def test_a_file_with_a_second_hard_link_is_not_appended_to(tmp_path):
    cwd = repo_at(tmp_path)
    other = tmp_path / "other.txt"
    other.write_text("untouched\n")
    os.link(other, make_state(tmp_path) / "events.jsonl")
    assert run([], hook("codex_cli", "post", cwd)) == 0
    assert other.read_text() == "untouched\n"


def test_a_folder_at_the_target_is_left_alone(tmp_path):
    cwd = repo_at(tmp_path)
    (make_state(tmp_path) / "events.jsonl").mkdir()
    assert run([], hook("codex_cli", "post", cwd)) == 0
    assert (state(tmp_path) / "events.jsonl").is_dir()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Windows has no FIFOs (os.mkfifo)")
def test_a_fifo_at_the_target_is_not_waited_on(tmp_path):
    cwd = repo_at(tmp_path)
    os.mkfifo(make_state(tmp_path) / "events.jsonl")
    done = threading.Event()

    def go():
        run([], hook("codex_cli", "post", cwd))
        done.set()

    threading.Thread(target=go, daemon=True).start()
    assert done.wait(20), "record-event blocked on a FIFO"


# ---- raw mode ---------------------------------------------------------------------------------------------------------

def test_raw_mode_appends_the_bytes_verbatim(tmp_path):
    cwd = repo_at(tmp_path)
    data = raw_line(hook("codex_cli", "post", cwd))
    assert run(["--raw"], data) == 0
    assert (state(tmp_path) / "raw-events.jsonl").read_bytes() == data + b"\n"


def test_raw_mode_with_an_inner_newline_writes_nothing(tmp_path):
    cwd = repo_at(tmp_path)
    data = b'{"hook_event_name":"PostToolUse",\n"session_id":"' + SID.encode() + b'","cwd":"' + cwd.encode() + b'"}'
    run(["--raw"], data)
    assert not (state(tmp_path) / "raw-events.jsonl").exists()


def test_raw_mode_takes_the_session_from_a_top_level_id_when_no_adapter_fits(tmp_path):
    cwd = repo_at(tmp_path)
    data = json.dumps({"session_id": SID, "cwd": cwd, "novel": 1}).encode()
    run(["--raw"], data)
    assert (state(tmp_path) / "raw-events.jsonl").read_bytes() == data + b"\n"


# ---- the command line: silent on every path ---------------------------------------------------------------------------

def stdin_bytes(monkeypatch, data: bytes) -> None:
    """Make sys.stdin a text stream over data, as a hook pipes it."""
    import io as _io
    monkeypatch.setattr(sys, "stdin", _io.TextIOWrapper(_io.BytesIO(data), encoding="utf-8"))


@pytest.mark.parametrize("data", [b"{broken", b"", b"[1,2]", b"\xff\xfe"])
def test_main_is_silent_for_bad_input(monkeypatch, capsys, data):
    stdin_bytes(monkeypatch, data)
    assert main(["record-event"]) == 0
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_main_is_silent_and_zero_when_the_recorder_raises(monkeypatch, capsys, tmp_path):
    stdin_bytes(monkeypatch, raw_line(hook("codex_cli", "post", repo_at(tmp_path))))

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(recorder, "record", boom)
    assert main(["record-event", "--agent", "codex_cli"]) == 0
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_main_routes_a_good_payload_to_the_recorder(monkeypatch, capsys, tmp_path):
    stdin_bytes(monkeypatch, raw_line(hook("codex_cli", "post", repo_at(tmp_path))))
    assert main(["record-event", "--agent", "codex_cli"]) == 0
    assert [x["agent"] for x in lines(tmp_path)] == ["codex_cli"]
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_the_help_lists_record_event(capsys):
    assert main(["--help"]) == 0
    assert "record-event" in capsys.readouterr().out


def test_run_prints_nothing_on_any_path(capsys, tmp_path):
    cwd = repo_at(tmp_path)
    run([], b"not json")
    run(["--agent", "nobody"], hook("codex_cli", "post", cwd))
    run(["--raw"], b"\n")
    run([], hook("codex_cli", "post", cwd))
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_bin_record_event_is_silent_when_the_package_cannot_be_imported(tmp_path):
    # bin imports session_verdict.cli on this route; recorder is imported inside cli.main, which swallows its errors,
    # so the package is broken at cli.py to reach the unguarded import
    root = tmp_path / "plugin-copy"
    here = Path(__file__).resolve().parent.parent
    for part in ("scripts", "src"):
        shutil.copytree(here / part, root / part, ignore=shutil.ignore_patterns("__pycache__"))
    (root / "src" / "session_verdict" / "cli.py").write_text("raise RuntimeError('broken')\n")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
    env.update({"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
                "XDG_STATE_HOME": str(tmp_path / "state")})
    done = subprocess.run([sys.executable, "-I", str(root / "scripts" / "session-verdict"), "record-event",
                           "--agent", "codex_cli"], input=b'{"session_id": "x"}', capture_output=True, env=env,
                          cwd=tmp_path, timeout=120, check=False)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def test_bin_record_event_is_silent_when_the_recorder_cannot_be_imported(tmp_path):
    # bin imports session_verdict.recorder inside its own try/except on this route; a broken recorder must not leak
    root = tmp_path / "plugin-copy"
    here = Path(__file__).resolve().parent.parent
    for part in ("scripts", "src"):
        shutil.copytree(here / part, root / part, ignore=shutil.ignore_patterns("__pycache__"))
    (root / "src" / "session_verdict" / "recorder.py").write_text("raise RuntimeError('broken')\n")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
    env.update({"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
                "XDG_STATE_HOME": str(tmp_path / "state")})
    done = subprocess.run([sys.executable, "-I", str(root / "scripts" / "session-verdict"), "record-event",
                           "--agent", "codex_cli"], input=b'{"session_id": "x"}', capture_output=True, env=env,
                          cwd=tmp_path, timeout=120, check=False)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
