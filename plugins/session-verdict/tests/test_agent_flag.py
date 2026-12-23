"""SV-V4: `check --agent NAME`. Other agents are not read yet, so their check is the no-session one, at most Can't tell.

The default (claude_code) run is unchanged; an unknown name is one line; --in-session finds the session from the env var
the agent's record names, or, for an agent with none, from the one recorded base for the repo in the state folder.
"""
import io
import json
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, sha, write

from session_verdict import readers
from session_verdict.cli import main

SID = "7b1e5a6f-0000-4000-8000-000000000016"
SID2 = "4c2a9d0e-0000-4000-8000-000000000016"
KIMI_SID = "9e8d7c6b-0000-4000-8000-000000000016"
WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
PASS = "3 passed in 0.10s"
SETTING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", f"print({PASS!r})"]}}
FAILING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", "import sys; sys.exit(1)"]}}
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "hook_input"

NO_SESSION_DIR = ("state", "session-verdict", "no-session")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("KIMI_CODE_SESSION_ID", raising=False)
    return home


def repo_with(tmp_path, setting=SETTING, name="repo") -> Path:
    """A repo on main with app.py and the setting, committed before any session."""
    repo = tmp_path / name
    files = {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(setting)}
    make_repo(repo, files, when=WHEN)
    write(repo, {"app.py": "x = 2\n"})
    return repo


def claude_session(tmp_path, repo) -> None:
    """A finished Claude session in repo whose final report claims the tests pass."""
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", PASS)
    w.say("All 3 tests pass.")
    w.finish()


def record_base(monkeypatch, capsys, repo: Path, sid: str) -> None:
    """Record a base for repo under session sid with the plugin's own SessionStart recorder."""
    text = (FIXTURES / "session_start_startup.json").read_text(encoding="utf-8")
    payload = json.loads(text.replace("@CWD@", json.dumps(str(repo))[1:-1]))
    payload.pop("_provenance", None)
    payload["session_id"] = sid
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8"))))
    assert main(["record-base"]) == 0
    capsys.readouterr()


def report(tmp_path) -> str:
    """The text of the no-session report in the default state folder."""
    return (tmp_path.joinpath(*NO_SESSION_DIR) / "session-verdict-report.html").read_text(encoding="utf-8")


def flat(text: str) -> str:
    """Text with every run of whitespace made one space."""
    return " ".join(text.split())


def test_default_agent_is_claude_code_and_its_output_is_unchanged(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    claude_session(tmp_path, repo)
    monkeypatch.chdir(repo)
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", sha(repo)]) == 0
    first = capsys.readouterr().out
    record = (tmp_path / "state" / "session-verdict" / SID / "record.json").read_bytes()
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", sha(repo), "--agent", "claude_code"]) == 0
    assert capsys.readouterr().out == first
    assert (tmp_path / "state" / "session-verdict" / SID / "record.json").read_bytes() == record


def test_an_unknown_agent_is_one_line_naming_it(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.chdir(repo)
    assert main(["check", "--agent", "foo", "--in-session"]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert err == 'session-verdict: agent "foo" is not supported\n'
    assert "CLAUDE_CODE_SESSION_ID" not in err


def test_in_session_finds_the_session_from_the_env_var_the_agent_names(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    monkeypatch.setenv("KIMI_CODE_SESSION_ID", KIMI_SID)
    monkeypatch.chdir(repo)
    assert main(["check", "--agent", "kimi_code", "--in-session", "--base", sha(repo)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Session verdict: Can't tell\n")
    own = tmp_path / "state" / "session-verdict" / KIMI_SID
    assert f"Report: {own / 'session-verdict-report.html'}" in out
    assert "reader work on a real session" in (own / "session-verdict-report.html").read_text(encoding="utf-8")
    assert not (tmp_path.joinpath(*NO_SESSION_DIR)).exists()  # not the shared no-session folder


def test_asks_path_and_the_in_session_report_name_the_same_folder_for_a_client_with_no_reader_in_session(
        tmp_path, capsys, monkeypatch):
    """The reproduced case: asks-path's folder and the report's folder differed (the report went to no-session)."""
    repo = repo_with(tmp_path)
    monkeypatch.chdir(repo)
    record_cursor_base(monkeypatch, capsys, repo, SID)
    assert main(["asks-path", "--agent", "cursor"]) == 0
    folder = Path(capsys.readouterr().out.strip())
    assert main(["check", "--agent", "cursor", "--in-session", "--base", sha(repo)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "Session verdict: Can't tell"
    assert (folder / "session-verdict-report.html").is_file() and folder.name == SID
    assert not tmp_path.joinpath(*NO_SESSION_DIR).exists()


def test_a_claude_variable_is_not_used_for_another_agent(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.chdir(repo)
    assert main(["check", "--agent", "kimi_code", "--in-session"]) == 2
    err = capsys.readouterr().err
    assert err == "session-verdict: --in-session needs KIMI_CODE_SESSION_ID, which kimi_code sets in a session\n"
    assert not (tmp_path / "state").exists()


def record_cursor_base(monkeypatch, capsys, repo: Path, sid: str) -> None:
    """Record a base for repo under session sid from a Cursor-shaped payload, which the recorder labels `cursor`."""
    payload = {"conversation_id": sid, "session_id": sid, "hook_event_name": "sessionStart",
               "workspace_roots": [str(repo)], "cwd": str(repo), "is_background_agent": False,
               "composer_mode": "agent", "transcript_path": None}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8"))))
    assert main(["record-base"]) == 0
    capsys.readouterr()


def test_the_state_folder_binding_refuses_zero_and_several_matches(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    other = repo_with(tmp_path, name="other")
    monkeypatch.chdir(repo)
    record_cursor_base(monkeypatch, capsys, other, KIMI_SID)
    # zero: the only record is for another repo
    assert main(["check", "--agent", "cursor", "--in-session"]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "cannot find a cursor session" in err
    # one: a record for this repo
    record_cursor_base(monkeypatch, capsys, repo, SID)
    assert main(["check", "--agent", "cursor", "--in-session", "--base", sha(repo)]) == 0
    assert capsys.readouterr().out.startswith("Session verdict: Can't tell\n")
    # two: a second record for this repo
    record_cursor_base(monkeypatch, capsys, repo, SID2)
    assert main(["check", "--agent", "cursor", "--in-session"]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "found 2 cursor sessions recorded" in err


@pytest.mark.parametrize("agent", ["cursor", "codex_cli", "factory_droid", "devin", "gemini_cli", "copilot"])
def test_a_base_another_agent_wrote_is_never_taken_and_the_refusal_says_what_to_do(tmp_path, capsys, monkeypatch,
                                                                                  agent):
    """The reproduced case: two Claude Code sessions' bases for this repo, then a non-Claude client's --in-session."""
    repo = repo_with(tmp_path)
    monkeypatch.chdir(repo)
    record_base(monkeypatch, capsys, repo, SID)
    record_base(monkeypatch, capsys, repo, SID2)
    for command in (["check", "--agent", agent, "--in-session"], ["asks-path", "--agent", agent]):
        assert main(command) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        err = captured.err
        assert err.count("\n") == 1 and "found 2" not in err and f"cannot find a {agent} session" in err
        assert f"check --agent {agent} --session <its id or file>" in err
    state = tmp_path / "state" / "session-verdict"
    assert sorted(p.name for p in state.iterdir()) == sorted([SID, SID2])
    assert sorted(p.name for p in (state / SID).iterdir()) == ["base.json"]


def test_a_claude_code_base_is_still_found_by_claude_code_in_session(tmp_path, capsys, monkeypatch):
    """The correct case: Claude Code takes its session from the env var and never from the recorded bases."""
    repo = repo_with(tmp_path)
    monkeypatch.chdir(repo)
    record_base(monkeypatch, capsys, repo, SID)
    record_base(monkeypatch, capsys, repo, SID2)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    assert main(["asks-path"]) == 0
    assert capsys.readouterr().out.strip().endswith(SID)


def test_an_unwitnessed_agent_is_capped_at_cant_tell_even_when_the_tests_pass(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    claude_session(tmp_path, repo)
    monkeypatch.chdir(repo)
    assert main(["check", "--agent", "cursor", "--session", SID, "--repo", str(repo), "--base", sha(repo)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Session verdict: Can't tell\n")
    text = flat(report(tmp_path))
    assert "reader work on a real session" in text
    assert "## What the agent said" not in report(tmp_path)
    assert "All 3 tests pass" not in text


def test_an_unwitnessed_agent_keeps_not_done_from_a_failed_rerun(tmp_path, capsys):
    repo = repo_with(tmp_path, setting=FAILING)
    assert main(["check", "--agent", "cursor", "--repo", str(repo), "--base", sha(repo), "--rerun"]) == 0
    assert capsys.readouterr().out.startswith("Session verdict: Not done\n")
    assert "reader work on a real session" in flat(report(tmp_path))


def test_a_witnessed_agent_with_no_reader_built_is_refused_in_one_line(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    real = readers.agents()
    real["cursor"] = {"witnessed": True, "session_id_env": None}
    monkeypatch.setattr("session_verdict.cli.agents", lambda: real)
    monkeypatch.setattr("session_verdict.cli.agent_info", lambda name: real[name])
    assert main(["check", "--agent", "cursor", "--repo", str(repo), "--base", sha(repo)]) == 2
    err = capsys.readouterr().err
    assert err == 'session-verdict: no session reader is built for agent "cursor" yet; nothing was checked\n'


def _opencode_export(path: Path) -> Path:
    """A one-command OpenCode export written inline: one assistant message holding a shell call that exited 0."""
    shell = {"type": "tool", "name": "shell", "state": {"status": "completed", "input": {"command": "echo hi",
             "workdir": "/w"}, "content": [{"type": "text", "text": "hi"}], "metadata": {"exit": 0}}}
    message = {"id": "msg_1", "seq": 1, "type": "assistant", "data": json.dumps({"agent": "build"})}
    part = {"message_id": "msg_1", "ordinal": 1, "type": "tool", "call_id": "prt_1",
            "data": json.dumps({"id": "prt_1", **shell})}
    path.write_text(json.dumps({"session_v2": [], "instruction_state": [], "session_message": [message],
                                "session_part": [part]}), encoding="utf-8")
    return path


def test_a_session_file_of_an_agent_with_a_reader_is_read_by_it(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    export = _opencode_export(tmp_path / "elsewhere-opencode-session.json")
    monkeypatch.chdir(repo)
    out_dir = tmp_path / "out"
    assert main(["check", "--agent", "opencode", "--session", str(export), "--repo", str(repo), "--base", sha(repo),
                 "--out", str(out_dir)]) == 0
    assert capsys.readouterr().out.startswith("Session verdict: ")
    record = json.loads((out_dir / "record.json").read_text(encoding="utf-8"))
    assert [e["kind"] for e in record["events"]] == ["shell"]


def test_a_session_file_inside_the_repo_or_with_a_child_is_refused(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    inside = _opencode_export(repo / "opencode-session.json")
    monkeypatch.chdir(repo)
    assert main(["check", "--agent", "opencode", "--session", str(inside), "--repo", str(repo),
                 "--base", sha(repo)]) == 2
    assert "inside the repo" in capsys.readouterr().err
    outside = _opencode_export(tmp_path / "opencode-session.json")
    assert main(["check", "--agent", "opencode", "--session", str(outside), "--repo", str(repo), "--base", sha(repo),
                 "--child", f"abcdefgh={outside}"]) == 2
    assert "takes none" in capsys.readouterr().err


@pytest.mark.parametrize("agent", ["codex_cli", "factory_droid"])
def test_a_claude_shaped_session_start_named_by_the_hook_is_found_by_that_client_and_not_by_another(
        tmp_path, capsys, monkeypatch, agent):
    """Codex and Droid send Claude Code's payload: only `record-base --agent NAME` labels the base as theirs."""
    repo = repo_with(tmp_path)
    monkeypatch.chdir(repo)
    text = (FIXTURES / "session_start_startup.json").read_text(encoding="utf-8")
    payload = json.loads(text.replace("@CWD@", json.dumps(str(repo))[1:-1]))
    payload.pop("_provenance", None)
    payload["session_id"] = SID
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8"))))
    assert main(["record-base", "--agent", agent]) == 0
    capsys.readouterr()
    assert main(["asks-path", "--agent", agent]) == 0
    assert capsys.readouterr().out.strip().endswith(SID)
    other = "cursor" if agent != "cursor" else "devin"
    assert main(["asks-path", "--agent", other]) == 2
    assert f"cannot find a {other} session" in capsys.readouterr().err
