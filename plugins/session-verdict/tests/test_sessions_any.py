"""SV-ANY-SESSION: past sessions of every agent whose transcript place a reader knows; `check --last` and `--pick`.

The Cursor lines are cut from an owner-run export (names, ids and paths already scrubbed); the Kimi and Gemini files
are written by hand in the shapes the readers' notes give.
"""
import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, write

from session_verdict import sessions
from session_verdict.cli import check, main
from session_verdict.recover import BY_REFLOG

CUR = "00000000-0000-4000-8000-000000000001"
KIM = "00000000-0000-4000-8000-000000000002"
GEM = "session-2026-12-05T10-00-00000003"
CLAUDE_ID = "5d1f2c3a-0000-4000-8000-0000000000c1"
BEFORE = "2026-12-05T08:00:00Z"
AFTER = "2026-12-05T11:00:00Z"
CURSOR_AT = "2026-12-05T10:00:00Z"  # 5:00 AM at UTC-5


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("KIMI_SHARE_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    (tmp_path / "home").mkdir()


def cursor_line(tag: str) -> str:
    text = f"<timestamp>{tag}</timestamp>\n<user_query>\nReview the repo, read-only.\nSecond line.\n</user_query>"
    return json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": text}]}})


def put_cursor(tmp_path, repo, tag="Saturday, Dec 5, 2026, 5:00 AM (UTC-5)", sid=CUR):
    slug = re.sub(r"[^A-Za-z0-9]+", "-", str(repo)).strip("-")  # "C:\\Users\\x" is "C-Users-x", as in a real export
    path = tmp_path / "home" / ".cursor" / "projects" / slug / "agent-transcripts" / sid / f"{sid}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(cursor_line(tag) + "\n", encoding="utf-8")
    return path


def put_kimi(tmp_path, repo):
    key = hashlib.md5(str(repo).encode(), usedforsecurity=False).hexdigest()
    folder = tmp_path / "home" / ".kimi" / "sessions" / key / KIM
    folder.mkdir(parents=True)
    (folder / "context.jsonl").write_text(json.dumps({"role": "user", "content": "kimi task\nmore"}) + "\n")
    (folder / "wire.jsonl").write_text(json.dumps({"type": "metadata"}) + "\n" +
                                       json.dumps({"timestamp": 1_796_464_800.0, "message": {}}) + "\n")
    return folder / "context.jsonl"


def put_gemini(tmp_path, repo, project_hash=None):
    path = tmp_path / "home" / ".gemini" / "tmp" / "proj" / "chats" / f"{GEM}.jsonl"
    path.parent.mkdir(parents=True)
    meta = {"sessionId": GEM, "projectHash": project_hash or hashlib.sha256(str(repo).encode()).hexdigest(),
            "startTime": "2026-12-05T10:00:00.000Z"}
    path.write_text(json.dumps(meta) + "\n" + json.dumps({"type": "user", "content": [{"text": "gemini task"}]}) + "\n")
    return path


def repo_with_history(tmp_path) -> Path:
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=BEFORE)
    write(repo, {"app.py": "x = 2\n"})
    commit_all(repo, "work", AFTER)
    return repo


def test_cursor_start_is_read_to_the_minute_in_utc(tmp_path):
    path = put_cursor(tmp_path, tmp_path / "repo")
    assert sessions.cursor_start(path) == CURSOR_AT


def test_a_cursor_time_with_no_offset_is_no_time(tmp_path):
    path = put_cursor(tmp_path, tmp_path / "repo", tag="Sunday, Nov 29, 2026, 11:23 AM (UTC offset removed)")
    assert sessions.cursor_start(path) is None


def test_every_known_agents_sessions_are_listed_with_time_folder_and_first_line(tmp_path):
    repo = repo_with_history(tmp_path)
    put_cursor(tmp_path, repo)
    put_kimi(tmp_path, repo)
    put_gemini(tmp_path, repo)
    w = SessionWriter(tmp_path / "config", str(repo), CLAUDE_ID, start="2026-12-05T09:00:00Z")
    w.human("claude task")
    w.finish()
    rows = {r.agent: r for r in sessions.discover(repo, tmp_path / "config", tmp_path / "home")}
    assert set(rows) == {"claude_code", "cursor", "kimi_code", "gemini_cli"}
    assert rows["claude_code"].prompt == "claude task" and rows["claude_code"].started == "2026-12-05T09:00:00.000Z"
    assert rows["cursor"].prompt == "Review the repo, read-only." and rows["cursor"].started == CURSOR_AT
    assert rows["kimi_code"].prompt == "kimi task" and rows["kimi_code"].started is not None
    assert rows["gemini_cli"].prompt == "gemini task" and rows["gemini_cli"].folder == str(repo)


def test_another_repos_sessions_are_not_listed(tmp_path):
    repo = repo_with_history(tmp_path)
    put_gemini(tmp_path, repo, project_hash="0" * 64)
    put_cursor(tmp_path, tmp_path / "elsewhere")
    assert sessions.discover(repo, tmp_path / "config", tmp_path / "home") == []


def test_list_shows_the_other_agents_with_their_times(tmp_path, monkeypatch, capsys):
    repo = repo_with_history(tmp_path)
    put_cursor(tmp_path, repo)
    monkeypatch.chdir(repo)
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert "cursor" in out and CUR in out and CURSOR_AT in out


def test_last_checks_the_newest_written_session_of_any_agent(tmp_path, monkeypatch, capsys):
    repo = repo_with_history(tmp_path)
    path = put_cursor(tmp_path, repo)
    os.utime(path, (2_000_000_000, 2_000_000_000))
    monkeypatch.chdir(repo)
    assert main(["check", "--last", "--out", str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert f"Checking cursor  {CUR}" in out and "Session verdict" in out


def test_last_with_no_past_session_checks_nothing(tmp_path, monkeypatch, capsys):
    repo = repo_with_history(tmp_path)
    monkeypatch.chdir(repo)
    assert main(["check", "--last"]) == 2
    assert "nothing was checked" in capsys.readouterr().err


def test_pick_checks_the_one_numbered(tmp_path, monkeypatch, capsys):
    repo = repo_with_history(tmp_path)
    put_cursor(tmp_path, repo)
    put_gemini(tmp_path, repo)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(sys, "stdin", io.StringIO("2\n"))
    assert main(["check", "--pick", "--out", str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert "1. " in out and "2. " in out and "Checking " in out


@pytest.mark.parametrize("answer", ["0", "9", "x", ""])
def test_pick_refuses_a_bad_number(tmp_path, monkeypatch, capsys, answer):
    repo = repo_with_history(tmp_path)
    put_cursor(tmp_path, repo)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(sys, "stdin", io.StringIO(answer + "\n"))
    assert main(["check", "--pick"]) == 2
    assert "nothing was checked" in capsys.readouterr().err


def test_last_and_pick_take_no_session(tmp_path, monkeypatch, capsys):
    repo = repo_with_history(tmp_path)
    monkeypatch.chdir(repo)
    assert main(["check", "--last", "--session", CLAUDE_ID]) == 2
    assert main(["check", "--last", "--pick"]) == 2


def test_a_cursor_session_with_no_hook_base_recovers_one_from_its_minute(tmp_path):
    repo = repo_with_history(tmp_path)
    path = put_cursor(tmp_path, repo)
    result = check(session_id=str(path), repo=repo, base=None, children={}, out_dir=tmp_path / "out",
                   config=tmp_path / "config", in_session=False, agent="cursor", source=path)
    page = Path(result.report_path).read_text(encoding="utf-8")
    assert "worked out from git history, not independent" in page
    assert result.verdict.value != "Done"  # Cursor keeps no results, so nothing it claims is backed


def test_a_cursor_session_with_no_offset_recovers_nothing_and_says_so(tmp_path):
    repo = repo_with_history(tmp_path)
    path = put_cursor(tmp_path, repo, tag="Saturday, Dec 5, 2026, 5:00 AM (UTC offset removed)")
    result = check(session_id=str(path), repo=repo, base=None, children={}, out_dir=tmp_path / "out",
                   config=tmp_path / "config", in_session=False, agent="cursor", source=path)
    page = Path(result.report_path).read_text(encoding="utf-8")
    assert "worked out from git history, not independent" not in page
    assert "No starting commit could be found in git history" in page
    assert BY_REFLOG  # the rule names exist for the report


def claude_session(tmp_path, repo, sid, prompt):
    w = SessionWriter(tmp_path / "config", str(repo), sid, start="2026-12-05T09:00:00Z")
    w.human(prompt)
    w.say("Done.")
    return w.finish()


def test_last_from_another_repo_never_checks_this_repos_session(tmp_path, monkeypatch, capsys):
    repo = repo_with_history(tmp_path)
    claude_session(tmp_path, repo, CLAUDE_ID, "task in the first repo")
    other = tmp_path / "other"
    make_repo(other, {"b.py": "y = 1\n"}, when=BEFORE)
    monkeypatch.chdir(other)
    assert main(["check", "--last", "--out", str(tmp_path / "out")]) == 2
    captured = capsys.readouterr()
    assert "nothing was checked" in captured.err and CLAUDE_ID not in captured.out
    monkeypatch.chdir(repo)  # the control: from its own repo the same session is the one checked
    assert main(["check", "--last", "--out", str(tmp_path / "out")]) == 0
    assert CLAUDE_ID in capsys.readouterr().out


def test_last_and_pick_choose_the_named_session_not_a_neighbour(tmp_path, monkeypatch, capsys):
    repo = repo_with_history(tmp_path)
    old_id, new_id = "5d1f2c3a-0000-4000-8000-0000000000d1", "5d1f2c3a-0000-4000-8000-0000000000d2"
    old = claude_session(tmp_path, repo, old_id, "first task")
    new = claude_session(tmp_path, repo, new_id, "second task")
    os.utime(old, (1_900_000_000, 1_900_000_000))
    os.utime(new, (2_000_000_000, 2_000_000_000))
    monkeypatch.chdir(repo)
    assert main(["check", "--last", "--out", str(tmp_path / "o1")]) == 0
    assert f"Checking claude_code  {new_id}" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\n"))
    assert main(["check", "--pick", "--out", str(tmp_path / "o2")]) == 0
    out = capsys.readouterr().out
    assert f"Checking claude_code  {old_id}" in out and f"Checking claude_code  {new_id}" not in out
