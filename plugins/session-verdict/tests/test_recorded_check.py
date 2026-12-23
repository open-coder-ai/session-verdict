"""SV-R0: `check` judges a session from its recording when it has no Claude Code transcript.

A recording is the events.jsonl that `record-event` wrote in the session's state folder. Every event below is written by
recorder.py from the synthetic hook payloads of test_recorder.py (the field names of each vendor's V0 record, not
captured from a running agent), so nothing here is hand-written. When a session is another agent's and nothing was
recorded, the check stops with exit status 2 in one line that names the agent.
"""
import json
import os
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, sha, write
from test_recorder import EVENTS, SID, hook
from test_recorder import run as record_event

from session_verdict.cli import main

WHEN = "2026-12-01T09:00:00Z"
CLAUDE_SID = "7b1e5a6f-0000-4000-8000-0000000000f2"
EMPTY_SID = "7b1e5a6f-0000-4000-8000-0000000000f3"
# devin's hook payload carries no session id, so its events cannot be recorded (test_recorder says so)
RECORDED_AGENTS = sorted(name for name in EVENTS if name != "devin")
NOT_RECORDED = ("session-verdict: no {agent} session was recorded: the session-verdict plugin's hooks were not running "
                "for it, so nothing was recorded\n")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return tmp_path


def repo_with(tmp_path: Path) -> Path:
    """A repo on main with app.py, committed before the session, then changed by it."""
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    write(repo, {"app.py": "x = 2\n"})
    return repo


def state(tmp_path: Path, sid: str) -> Path:
    """The session's state folder, where record-event and check both work."""
    return tmp_path / "state" / "session-verdict" / sid


def record_calls(agent: str, cwd: str) -> None:
    """Drive record-event with the agent's pre and post hook payloads for one call; they name SID."""
    assert record_event(["--agent", agent], hook(agent, "pre", cwd)) == 0
    assert record_event(["--agent", agent], hook(agent, "post", cwd)) == 0


def flat(text: str) -> str:
    """Text with every run of whitespace made one space."""
    return " ".join(text.split())


@pytest.mark.parametrize("agent", RECORDED_AGENTS)
def test_a_recorded_session_of_another_agent_gets_a_verdict(isolated, capsys, agent):
    repo = repo_with(isolated)
    record_calls(agent, str(repo))
    lines = (state(isolated, SID) / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["agent"] for x in lines] == [agent, agent]
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", sha(repo)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Session verdict: ")
    text = (state(isolated, SID) / "record.json").read_text(encoding="utf-8")
    assert "The agent's own plugin recorded these events" in text
    assert "events.jsonl" in text


@pytest.mark.parametrize("agent", RECORDED_AGENTS)
def test_the_agent_flag_names_the_recorded_agent_and_judges_the_same_way(isolated, capsys, agent):
    repo = repo_with(isolated)
    record_calls(agent, str(repo))
    assert main(["check", "--agent", agent, "--session", SID, "--repo", str(repo), "--base", sha(repo)]) == 0
    with_flag = capsys.readouterr().out
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", sha(repo)]) == 0
    assert capsys.readouterr().out == with_flag


def test_a_recording_of_another_agent_is_refused_for_a_different_agent_flag(isolated, capsys):
    repo = repo_with(isolated)
    record_calls("cursor", str(repo))
    assert main(["check", "--agent", "codex_cli", "--session", SID, "--repo", str(repo)]) == 2
    err = capsys.readouterr().err
    assert err == "session-verdict: the recording for session " + SID + " is cursor's, not codex_cli's; nothing was " \
                  "checked\n"
    assert not state(isolated, SID).joinpath("session-verdict-report.html").exists()


def test_no_recording_for_another_agent_stops_in_one_line(isolated, capsys):
    repo = repo_with(isolated)
    assert main(["check", "--agent", "cursor", "--session", EMPTY_SID, "--repo", str(repo)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == NOT_RECORDED.format(agent="cursor")
    assert captured.err.count("\n") == 1
    assert "Session verdict" not in captured.err
    assert not state(isolated, EMPTY_SID).exists()


def test_no_recording_and_no_transcript_for_the_default_agent_is_unchanged(isolated, capsys):
    repo = repo_with(isolated)
    assert main(["check", "--session", EMPTY_SID, "--repo", str(repo)]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "no session " + EMPTY_SID in err
    assert "no cursor session was recorded" not in err


def test_a_claude_code_session_is_judged_from_its_transcript_even_with_a_stray_recording(isolated, capsys):
    repo = repo_with(isolated)
    writer = SessionWriter(isolated / "config", str(repo), CLAUDE_SID)
    writer.human("fix the app")
    writer.bash("python3 -m pytest -q", "3 passed in 0.10s")
    writer.say("All 3 tests pass.")
    writer.finish()
    assert main(["check", "--session", CLAUDE_SID, "--repo", str(repo), "--base", sha(repo)]) == 0
    plain = capsys.readouterr().out
    plain_record = (state(isolated, CLAUDE_SID) / "record.json").read_bytes()
    # a recording under the same id must not replace the transcript the Claude reader feeds
    stray = state(isolated, CLAUDE_SID)
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "events.jsonl").write_text(json.dumps({"schema": 1, "agent": "cursor"}) + "\n", encoding="utf-8")
    assert main(["check", "--session", CLAUDE_SID, "--repo", str(repo), "--base", sha(repo)]) == 0
    assert capsys.readouterr().out == plain
    assert (state(isolated, CLAUDE_SID) / "record.json").read_bytes() == plain_record


def test_a_recording_link_is_refused_by_the_reader_and_said_so(isolated, capsys):
    repo = repo_with(isolated)
    target = isolated / "elsewhere.jsonl"
    target.write_text("", encoding="utf-8")
    folder = state(isolated, SID)
    folder.mkdir(parents=True)
    os.symlink(target, folder / "events.jsonl")
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", sha(repo)]) == 0
    assert "The recorded events file was not read: it is a link." in flat(
        (folder / "session-verdict-report.html").read_text(encoding="utf-8"))
