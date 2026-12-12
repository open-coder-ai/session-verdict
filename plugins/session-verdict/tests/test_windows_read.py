"""Reading a Windows session: the project folder, the Windows home, the stream encoding, and a check that starts.

The fixture is a slice of a real, redacted Claude Code session on Windows (cwd `C:\\work\\dryrun13`,
Git Bash commands, `\\r\\n` in tool output). The entry script is started with SESSION_VERDICT_TEST_WINDOWS=1, the
test-only variable that lets the suite run it on Windows while the refusal stands for users (removed at SV-W8).
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, sha

from session_verdict import cli, gitrepo
from session_verdict.locate import find_session, list_candidates
from session_verdict.records import read_jsonl

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "windows" / "session.jsonl"
SID = "00000000-0000-4000-8000-000000000002"
FOLDER = "C--work-dryrun13"  # what Claude Code names the project folder for C:\work\dryrun13
WHEN = "2026-12-04T01:00:00Z"


def entry_env(tmp_path, **extra):
    """An environment for the entry script: no inherited GIT_ or CLAUDE_ names, state and config in tmp paths."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CLAUDE_"))}
    env.update(HOME=str(tmp_path / "home"), USERPROFILE=str(tmp_path / "home"), XDG_STATE_HOME=str(tmp_path / "state"),
               LOCALAPPDATA=str(tmp_path / "local"), CLAUDE_CONFIG_DIR=str(tmp_path / "config"),
               SESSION_VERDICT_TEST_WINDOWS="1", **extra)
    return env


def place_fixture(tmp_path) -> Path:
    """The fixture slice under <config>/projects/<Windows-style folder>/<id>.jsonl."""
    target = tmp_path / "config" / "projects" / FOLDER / f"{SID}.jsonl"
    target.parent.mkdir(parents=True)
    target.write_bytes(FIXTURE.read_bytes())
    return target


def test_the_fixture_is_a_windows_transcript_and_carries_no_real_identity():
    text = FIXTURE.read_text(encoding="utf-8")
    assert "C:\\\\work\\\\dryrun13" in text
    assert not re.search(r"(?i)gmail|@[a-z0-9-]+\.(com|org)|sk-ant|ghp_", text)


def test_a_session_is_found_in_a_windows_style_project_folder(tmp_path):
    placed = place_fixture(tmp_path)
    assert find_session(tmp_path / "config", SID) == placed
    records = read_jsonl(placed, root=tmp_path / "config").records
    assert records and {r.data.get("cwd") for r in records} == {"C:\\work\\dryrun13"}


def test_the_builder_names_the_folder_as_claude_code_does(tmp_path):
    w = SessionWriter(tmp_path / "config", "C:\\work\\dry.run13", "0a1b2c3d-0000-4000-8000-00000000000a")
    w.human("go")
    path = w.finish()
    assert path.parent.name == "C--work-dry-run13"
    assert path.parent.parent == tmp_path / "config" / "projects"


def test_the_windows_cwd_is_listed_for_the_repo_only_when_it_is_that_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    place_fixture(tmp_path)
    assert list_candidates(tmp_path / "config", repo) == []


@pytest.mark.parametrize("env,expected", [
    ({"HOME": "H", "USERPROFILE": "U"}, "H"),
    ({"USERPROFILE": "U"}, "U"),
    ({}, ""),
])
def test_home_is_home_then_userprofile_on_windows(monkeypatch, env, expected):
    fake = types.SimpleNamespace(name="nt", environ=env)
    monkeypatch.setattr(gitrepo, "os", fake)
    assert gitrepo._home() == expected


def test_home_is_only_home_on_posix(monkeypatch):
    fake = types.SimpleNamespace(name="posix", environ={"USERPROFILE": "U"})
    monkeypatch.setattr(gitrepo, "os", fake)
    assert gitrepo._home() == ""


def test_windows_gets_a_utf8_stream_and_posix_is_left_alone(monkeypatch):
    for name, expected in (("nt", "utf-8"), ("posix", "cp1252")):
        out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict", newline="")
        err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        monkeypatch.setattr(cli, "os", types.SimpleNamespace(name=name))
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(sys, "stderr", err)
        cli._utf8_streams()
        assert out.encoding == expected and err.encoding == "utf-8"
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="")
    monkeypatch.setattr(cli, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(sys, "stdout", out)
    cli._utf8_streams()
    print("arrow \u2192 tick \u2713", file=out)
    out.flush()
    assert out.buffer.getvalue().decode("utf-8") == "arrow \u2192 tick \u2713\n"


@pytest.mark.skipif(os.name != "nt", reason="a Windows pipe uses the ANSI code page; POSIX streams are not changed")
def test_non_ascii_prints_under_a_cp1252_pipe(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    w = SessionWriter(tmp_path / "config", str(repo), "0a1b2c3d-0000-4000-8000-00000000000a")
    w.human("make the arrow \u2192 and the tick \u2713 work")
    w.finish()
    done = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve().parent.parent / "bin" / "session-verdict"),
                           "list", "--repo", str(repo)], env=entry_env(tmp_path, PYTHONIOENCODING="cp1252"),
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    assert "make the arrow \u2192 and the tick \u2713 work" in done.stdout.decode("utf-8")
    assert b"UnicodeEncodeError" not in done.stderr


def test_check_in_session_prints_a_report_for_the_windows_transcript(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    place_fixture(tmp_path)
    script = Path(__file__).resolve().parent.parent / "bin" / "session-verdict"
    done = subprocess.run([sys.executable, "-I", str(script), "check", "--in-session", "--base", sha(repo)],
                          env=entry_env(tmp_path, CLAUDE_CODE_SESSION_ID=SID), cwd=repo, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=180, check=False)
    lines = done.stdout.decode("utf-8").splitlines()
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert lines[0].startswith("Session verdict: ") and lines[1].startswith("Why: ")
    assert lines[2].startswith("Report: ") and lines[3].startswith("SHA-256: ")
    assert Path(lines[2][len("Report: "):]).is_file()


def _nothing() -> None:
    """A child that returns at once."""


def _sleeps() -> None:
    """A child that overruns any limit."""
    import time

    time.sleep(60)


def test_a_child_with_a_time_limit_runs_on_fork_or_spawn():
    from childrun import finishes

    assert finishes(_nothing, (), 20) == (True, 0)
    done, _ = finishes(_sleeps, (), 1)
    assert done is False
