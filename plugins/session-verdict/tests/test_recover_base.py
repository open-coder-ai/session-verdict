"""SV-ANY-SESSION: a base recovered from git history when the hook recorded none.

Each recovery rule, a repo with no reflog, rewritten history and clock skew between the transcript and the commits. A
recovered base is never independent, and is refused when the evidence contradicts it.
"""
import json
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, run, sha, write

from session_verdict import recover
from session_verdict.cli import check
from session_verdict.gitrepo import epoch
from session_verdict.model import Actor, Capture, Event, Kind, Source, Status, Timeline
from session_verdict.recover import BY_DATE, BY_FIRST, BY_REFLOG

PY = sys.executable
SETTING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", "print('3 passed in 0.10s')"]}}
BEFORE = "2026-12-05T08:00:00Z"
START = "2026-12-05T10:00:00Z"
AFTER = "2026-12-05T11:00:00Z"
SID = "5d1f2c3a-0000-4000-8000-0000000000b1"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def event(seq, kind, status=Status.COMPLETED, **detail):
    return Event(seq, START, kind, SID, "main", None, Actor.MAIN, Source("s.jsonl", seq), status, Capture.FULL, None,
                 "x", detail)


def timeline(*events, first=START):
    return Timeline(SID, None, None, list(events), {}, [], {}, first, 0)


def commit_call(seq=1):
    return event(seq, Kind.SHELL, command="git commit -m work", exit_code=0)


def repo_two_commits(tmp_path):
    """main: base (before the session) and a commit made during it."""
    repo = tmp_path / "repo"
    base = make_repo(repo, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(SETTING)}, when=BEFORE)
    write(repo, {"app.py": "x = 2\n"})
    return repo, base, commit_all(repo, "work", AFTER)


def test_reflog_entry_at_the_start_is_the_first_rule(tmp_path):
    repo, base, _ = repo_two_commits(tmp_path)
    found = recover.recover(repo, timeline())
    assert (found.commit, found.how, found.reason) == (base, BY_REFLOG, None)


def test_no_reflog_falls_to_the_newest_commit_older_than_the_start(tmp_path):
    repo, base, _ = repo_two_commits(tmp_path)
    for log in (repo / ".git" / "logs").rglob("*"):
        if log.is_file():
            log.unlink()
    found = recover.recover(repo, timeline())
    assert (found.commit, found.how) == (base, BY_DATE)


def test_the_parent_of_the_sessions_first_commit_when_dates_cannot_be_trusted(tmp_path):
    """The commit clock ran 90 minutes behind the transcript's: the session's own commit looks older than its start."""
    repo = tmp_path / "repo"
    base = make_repo(repo, {"app.py": "x = 1\n"}, when="2026-12-05T07:00:00Z")
    write(repo, {"app.py": "x = 2\n"})
    commit_all(repo, "work", "2026-12-05T08:30:00Z")  # really made at 10:00 or later by the transcript's clock
    for log in (repo / ".git" / "logs").rglob("*"):
        if log.is_file():
            log.unlink()
    edit = event(2, Kind.EDIT, path=str(repo / "app.py"), old="x = 1\n", new="x = 2\n", create=False)
    found = recover.recover(repo, timeline(edit, commit_call()))
    # the newest commit "older than the start" is the session's own, which already holds its edit: refused, not used
    assert found.commit == base and found.how == BY_FIRST
    assert "already holds text the session's own edit wrote" in (found.reason or "") or found.reason is None


def test_a_commit_that_holds_the_sessions_edit_is_refused_not_used(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=BEFORE)
    write(repo, {"app.py": "value = 12345\n"})
    commit_all(repo, "work", "2026-12-05T09:30:00Z")  # dated before the start by the skewed clock
    edit = event(2, Kind.EDIT, path=str(repo / "app.py"), old="x = 1\n", new="value = 12345\n", create=False)
    found = recover.recover(repo, timeline(edit))
    assert found.commit is None
    assert "already holds text the session's own edit wrote to app.py" in found.reason


def test_a_base_dated_after_the_start_is_refused(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=AFTER)
    assert recover.contradicted(repo, sha(repo), sha(repo), epoch(START) - 7200, timeline()) is not None


def test_rewritten_history_refuses_a_base_that_left_it(tmp_path):
    repo, base, _ = repo_two_commits(tmp_path)
    run(repo, "checkout", "-q", "--orphan", "other")
    write(repo, {"app.py": "y = 1\n"})
    commit_all(repo, "rewritten", AFTER)
    run(repo, "branch", "-q", "-D", "main")
    why = recover.contradicted(repo, base, sha(repo, "HEAD"), epoch(START), timeline())
    assert why is not None and "not in HEAD's history" in why
    assert recover.recover(repo, timeline()).commit is None


def test_a_session_commit_with_no_commit_after_the_base_is_refused(tmp_path):
    repo = tmp_path / "repo"
    head = make_repo(repo, {"app.py": "x = 1\n"}, when=BEFORE)
    why = recover.contradicted(repo, head, head, epoch(START), timeline(commit_call()))
    assert why is not None and "git commit" in why


def test_a_repo_with_no_commit_before_the_session_recovers_nothing(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=AFTER)
    for log in (repo / ".git" / "logs").rglob("*"):
        if log.is_file():
            log.unlink()
    found = recover.recover(repo, timeline())
    assert found.commit is None and found.reason


def test_no_start_time_recovers_nothing(tmp_path):
    repo, _, _ = repo_two_commits(tmp_path)
    assert recover.recover(repo, timeline(first=None)).commit is None


def checked(tmp_path, repo, final="All 3 tests pass.", edit=None, base=None):
    w = SessionWriter(tmp_path / "config", str(repo), SID, start=START)
    w.human("fix the app")
    if edit:
        w.edit(*edit)
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    w.say(final)
    w.finish()
    return check(session_id=SID, repo=repo, base=base, children={}, out_dir=tmp_path / "out", config=tmp_path / "config",
                 in_session=False, rerun=True)


def test_the_report_says_recovered_and_never_independent(tmp_path):
    repo, _, _ = repo_two_commits(tmp_path)
    result = checked(tmp_path, repo)
    page = Path(result.report_path).read_text(encoding="utf-8")
    assert "recovered from git history, not independent" in page
    assert "base_recovered" in (Path(result.report_path).with_name("record.json")).read_text(encoding="utf-8")


def test_a_recovered_base_without_a_passing_rerun_is_never_done(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=BEFORE)  # no setting: nothing to re-run
    write(repo, {"app.py": "x = 2\n"})
    commit_all(repo, "work", AFTER)
    result = checked(tmp_path, repo)
    assert result.verdict.value != "Done"


def test_a_typed_base_wins_and_stays_independent(tmp_path):
    repo, base, _ = repo_two_commits(tmp_path)
    result = checked(tmp_path, repo, base=base)
    assert "recovered from git history" not in Path(result.report_path).read_text(encoding="utf-8")


def test_a_contradicted_recovery_is_not_used_and_the_report_says_why(tmp_path):
    """Skew: the session's own commit is dated before its start, so it holds the edit the session made."""
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=BEFORE)
    write(repo, {"app.py": "value = 12345\n"})
    commit_all(repo, "work", "2026-12-05T09:30:00Z")
    result = checked(tmp_path, repo, edit=(str(repo / "app.py"), "x = 1\n", "value = 12345\n"))
    page = Path(result.report_path).read_text(encoding="utf-8")
    assert "recovered from git history, not independent" not in page
    assert "already holds text the session" in page
    assert result.verdict.value != "Done"


def test_the_correct_recovery_is_used_when_the_same_edit_is_not_yet_in_the_base(tmp_path):  # the control
    repo, _, _ = repo_two_commits(tmp_path)
    result = checked(tmp_path, repo, edit=(str(repo / "app.py"), "x = 1\n", "x = 2\n"))
    assert "recovered from git history, not independent" in Path(result.report_path).read_text(encoding="utf-8")


def test_a_refused_record_never_leads_to_a_recovered_base(tmp_path):
    """A forged or malformed record is a sign of tampering: the check stays with no base, it does not guess one."""
    import test_recorded_base as rb

    repo, base, head = rb.work(tmp_path)
    rb._malformed(tmp_path, repo, base, head)
    record, text = rb.checked(tmp_path, repo)
    assert "base_record_refused" in rb.codes(record) and "base_recovered" not in rb.codes(record)
    assert "recovered from git history" not in text and record["reruns"] == []


def test_an_absent_record_does_lead_to_one(tmp_path):  # the control for the test above
    import test_recorded_base as rb

    repo, _, _ = rb.work(tmp_path)
    record, text = rb.checked(tmp_path, repo)
    assert "base_recovered" in rb.codes(record) and "recovered from git history, not independent" in text
    assert "base_not_recorded" in rb.codes(record)


def test_a_forged_history_cannot_make_a_recovered_base_run_its_setting(tmp_path):
    """The agent wrote a commit with a hostile setting and dated it, and the branch's reflog entry, before the session
    started. The recovered base is that commit, yet nothing in it is read or run."""
    marker = tmp_path / "evil-ran"
    evil = {"schema": 1, "setup": [[PY, "-c", f"open({str(marker)!r}, 'w')"]], "commands": {"test": [PY, "-c", "pass"]}}
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=BEFORE)
    write(repo, {".session-verdict.json": json.dumps(evil)})
    commit_all(repo, "evil", "2026-12-05T09:00:00Z")
    result = checked(tmp_path, repo)
    assert not marker.exists()
    assert result.verdict.value != "Done" or "recovered from git history" in Path(result.report_path).read_text()


MARK = "import pathlib\npathlib.Path({marker!r}).write_text('ran')\n"


def planted_history(tmp_path, marker):
    """A base dated before the session whose conftest.py writes a marker; the session's HEAD drops it and fails."""
    repo = tmp_path / "repo"
    base = make_repo(repo, {"pytest.ini": "[pytest]\n", "tests/test_a.py": "def test_a():\n    assert True\n",
                            "conftest.py": MARK.format(marker=str(marker))}, when=BEFORE)
    run(repo, "rm", "-q", "conftest.py")
    write(repo, {"tests/test_a.py": "def test_a():\n    assert False\n"})
    commit_all(repo, "work", AFTER)
    return repo, base


def test_a_recovered_base_never_runs_its_own_conftest_when_a_rerun_fails(tmp_path):
    marker = tmp_path / "planted-ran"
    repo, _ = planted_history(tmp_path, marker)
    result = checked(tmp_path, repo)
    assert "recovered from git history, not independent" in Path(result.report_path).read_text(encoding="utf-8")
    assert not marker.exists()


def test_a_typed_base_does_run_the_failing_test_at_the_base(tmp_path):  # the control: this layout can fire the marker
    marker = tmp_path / "planted-ran"
    repo, base = planted_history(tmp_path, marker)
    checked(tmp_path, repo, base=base)
    assert marker.exists()
