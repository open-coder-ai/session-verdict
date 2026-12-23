"""Review group C fix round 1: text that was skipped or refused stops the verdict at Can't tell, never at Done."""
import os

import pytest
from builders import SessionWriter
from htmltext import report_text
from review_c import SID, check_main, done_session, repo_with, state

from session_verdict import records
from session_verdict.records import read_jsonl

CHILD = "session_01childAAAA"
CHILD_SID = "9e8d7c6b-0000-4000-8000-0000000000c2"
BIG = b'{"type":"user","x":"' + b"y" * 3000 + b'"}\n'


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def first_line(tmp_path) -> str:
    """The report's verdict line."""
    return report_text(state(tmp_path).joinpath("session-verdict-report.html")).splitlines()[0]


def test_a_last_line_over_the_cap_stops_a_done_at_cant_tell(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    path = done_session(tmp_path, repo)
    assert check_main(repo) == 0 and first_line(tmp_path) == "# Session verdict: Done"
    with open(path, "ab") as f:
        f.write(BIG)
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 2000)
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert first_line(tmp_path) == "# Session verdict: Can't tell"
    assert "1 line is longer than 2000 bytes and was not read" in report and "Affects: every claim" in report


def test_an_over_cap_line_in_a_subagent_file_stops_the_verdict(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    sub = w.spawn_subagent("tests", "run the tests", agent_id="a1b2c3d4e5f60718")
    sub.bash("python3 -m pytest -q", "3 passed in 0.10s")
    sub.say("All 3 tests pass.")
    sub.finish()
    w.say("All 3 tests pass.")
    w.finish()
    assert check_main(repo) == 0 and first_line(tmp_path) == "# Session verdict: Done"
    with open(sub.path, "ab") as f:
        f.write(BIG + BIG)
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 2000)
    assert check_main(repo) == 0
    report = " ".join(report_text(state(tmp_path).joinpath("session-verdict-report.html")).split())
    assert first_line(tmp_path) == "# Session verdict: Can't tell"
    assert "2 lines are longer than 2000 bytes and were not read" in report


def test_a_record_cap_before_a_correction_stops_the_verdict(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    w.say("All 3 tests pass.")
    w.say("Correction: nothing was verified.")
    path = w.finish()
    count = len(read_jsonl(path).records)
    monkeypatch.setattr(records, "MAX_RECORDS", count - 1)
    assert check_main(repo) == 0
    assert first_line(tmp_path) == "# Session verdict: Can't tell"
    assert "record_cap" in state(tmp_path).joinpath("record.json").read_text(encoding="utf-8")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_a_refused_subagent_file_stops_the_verdict_and_says_so_once(tmp_path):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    sub = w.spawn_subagent("tests", "run the tests", agent_id="a1b2c3d4e5f60718")
    sub.say("done")
    sub.finish()
    w.say("All 3 tests pass.")
    w.finish()
    sub.path.unlink()
    sub.path.with_name("agent-a1b2c3d4e5f60718.meta.json").unlink()
    os.mkfifo(sub.path)
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert first_line(tmp_path) == "# Session verdict: Can't tell"
    assert "not a regular file" in report
    assert "had not finished" not in report and "could not be linked" not in report


def test_a_refused_child_export_stops_the_verdict(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    w.child_session("run the suite remotely", CHILD)
    w.child_report(CHILD, "All 3 tests pass.")
    w.say("All 3 tests pass.")
    main_file = w.finish()
    child = SessionWriter(tmp_path / "export", "/remote/repo", CHILD_SID, start="2026-12-02T08:00:00Z")
    child.human("run the suite remotely")
    child.say("All 3 tests pass.")
    export = child.finish()
    assert check_main(repo, "--child", f"{CHILD}={export}") == 0
    assert first_line(tmp_path) == "# Session verdict: Done"
    monkeypatch.setattr(records, "MAX_FILE_BYTES", max(os.path.getsize(main_file), 1) + 1)
    with open(export, "ab") as f:
        f.write(b" " * os.path.getsize(main_file))
    assert check_main(repo, "--child", f"{CHILD}={export}") == 0
    assert first_line(tmp_path) == "# Session verdict: Can't tell"


def test_a_state_folder_swapped_for_a_link_after_the_vet_is_not_followed(tmp_path, monkeypatch, capsys):
    from session_verdict import cli

    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    real = cli._vet_state

    def swap(root, parts):
        real(root, parts)
        root.mkdir(parents=True, exist_ok=True)
        # the first folder below the root: session-verdict on POSIX, the session's own folder on Windows, where the
        # root is session-verdict itself
        os.symlink(elsewhere, root / parts[0])

    monkeypatch.setattr(cli, "_vet_state", swap)
    assert check_main(repo) == 2
    assert "symlink" in capsys.readouterr().err and list(elsewhere.rglob("*")) == []
