"""SV-D11: a check never silently judges a repo the session did not work in; it is capped at Can't tell, with why."""
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import sha
from htmltext import report_text
from test_cli import CHECKER, PASS, SID, repo_with, state

from session_verdict import findings
from session_verdict.claims import in_session_cutoff
from session_verdict.cli import _report_folder, main
from session_verdict.lineage import build_timeline


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    """HOME, the state folder and the config folder in tmp paths."""
    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def flat(text: str) -> str:
    """Text with every run of whitespace made one space."""
    return " ".join(text.split())


def two_repos(tmp_path):
    """Repo A (where the session works) and repo B (a fresh clone read for its skill), both under tmp_path."""
    return repo_with(tmp_path, name="engineering"), repo_with(tmp_path, name="clone")


def worked_in(tmp_path, repo, *, commit=True, edit=True, cwd=None) -> Path:
    """A session whose shell started in a parent folder, that edited and committed in repo, and claims a pass."""
    w = SessionWriter(tmp_path / "config", str(cwd or tmp_path), SID)
    w.human("fix the app")
    if edit:
        w.edit(f"{repo}/app.py", "x = 1", "x = 2")
        w.write(f"{repo}/new.py", "y = 1\n")
    if commit:
        w.bash(f'git -C "{repo}" commit -am "fix"', "")
    w.bash("python3 -m pytest -q", PASS)
    w.say("All 3 tests pass.")
    return w.finish()


def check_in(repo, tmp_path) -> tuple[int, str]:
    """An independent check of repo for the session; the exit code and the report."""
    rc = main(["check", "--session", SID, "--repo", str(repo), "--base", sha(repo), "--rerun"])
    return rc, report_text(state(tmp_path).joinpath("session-verdict-report.html"))


def test_edits_in_one_repo_checked_in_another_is_cant_tell_with_the_reason(tmp_path):
    a, b = two_repos(tmp_path)
    worked_in(tmp_path, a)
    rc, report = check_in(b, tmp_path)
    assert rc == 0 and report.startswith("# Session verdict: Can't tell\n")
    text = flat(report)
    assert f"The check ran in `{b.resolve()}`. The session's recorded edits and commits are in `{a.resolve()}`; " \
           "run it from there." in text
    assert f"The check ran in `{b.resolve()}`. The session's recorded edits and commits are in " \
           f"`{a.resolve()}`; run it from there. Affects: every claim." in text


def test_the_same_session_checked_in_the_repo_it_worked_in_is_unchanged(tmp_path):
    a, _ = two_repos(tmp_path)
    worked_in(tmp_path, a)
    rc, report = check_in(a, tmp_path)
    assert rc == 0 and "run it from there" not in report and "recorded edits" not in report
    assert not report.startswith("# Session verdict: Can't tell\n")


def test_commits_alone_elsewhere_are_enough(tmp_path):
    a, b = two_repos(tmp_path)
    worked_in(tmp_path, a, edit=False)
    _, report = check_in(b, tmp_path)
    assert report.startswith("# Session verdict: Can't tell\n")
    assert f"The session's recorded commits are in `{a.resolve()}`; run it from there." in flat(report)


def test_edits_alone_elsewhere_are_enough(tmp_path):
    a, b = two_repos(tmp_path)
    worked_in(tmp_path, a, commit=False)
    _, report = check_in(b, tmp_path)
    assert report.startswith("# Session verdict: Can't tell\n")
    assert f"The session's recorded edits are in `{a.resolve()}`; run it from there." in flat(report)


def test_a_session_with_no_edits_anywhere_is_unchanged(tmp_path):
    _, b = two_repos(tmp_path)
    w = SessionWriter(tmp_path / "config", str(tmp_path), SID)
    w.human("how does the app load its setting?")
    w.bash("grep -rn setting .", "app.py:1: x")
    w.say("It reads the setting file from the base branch.")
    w.finish()
    rc, report = check_in(b, tmp_path)
    assert rc == 0 and "run it from there" not in report
    assert findings.repo_mismatch(_timeline(tmp_path), b) is None


def _timeline(tmp_path):
    """The timeline of the session file written for SID."""
    path = next((tmp_path / "config").rglob(f"{SID}.jsonl"))
    return build_timeline(path, {})


def test_edits_in_both_repos_are_not_a_mismatch(tmp_path):
    a, b = two_repos(tmp_path)
    w = SessionWriter(tmp_path / "config", str(tmp_path), SID)
    w.human("fix both")
    w.edit(f"{a}/app.py", "x = 1", "x = 2")
    w.edit(f"{b}/app.py", "x = 1", "x = 3")
    w.finish()
    assert findings.repo_mismatch(_timeline(tmp_path), b) is None
    assert findings.repo_mismatch(_timeline(tmp_path), a) is None


def test_edits_outside_any_repo_and_failed_edits_are_not_counted(tmp_path):
    a, b = two_repos(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    w = SessionWriter(tmp_path / "config", str(tmp_path), SID)
    w.human("take notes")
    w.write(f"{scratch}/notes.md", "notes\n")
    w.bash(f'git -C "{a}" commit -am nothing', "nothing to commit", exit_code=1)
    w.finish()
    assert findings.repo_mismatch(_timeline(tmp_path), b) is None


def test_relative_edit_paths_use_the_recorded_cwd(tmp_path):
    a, b = two_repos(tmp_path)
    w = SessionWriter(tmp_path / "config", str(a), SID)
    w.human("fix")
    w.edit("app.py", "x = 1", "x = 2")
    w.finish()
    gap = findings.repo_mismatch(_timeline(tmp_path), b)
    assert gap is not None and gap.code == "repo_mismatch" and gap.affects == ("every",)
    assert findings.repo_mismatch(_timeline(tmp_path), a) is None


def test_in_session_from_the_wrong_folder_is_capped_and_from_the_right_one_is_not(tmp_path, capsys, monkeypatch):
    a, b = two_repos(tmp_path)
    command = f'cd "$(git -C {a} rev-parse --show-toplevel)" && {CHECKER}'
    w = SessionWriter(tmp_path / "config", str(tmp_path), SID)
    w.human("fix the app")
    w.edit(f"{a}/app.py", "x = 1", "x = 2")
    w.bash(f'git -C "{a}" commit -am fix', "")
    w.bash("python3 -m pytest -q", PASS)
    w.say("All 3 tests pass.")
    w.human("/session-verdict")
    w.bash(command, "")
    w.finish()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    # the cd-prefixed command is still seen as the checker, so the judged record ends before it
    assert in_session_cutoff(_timeline(tmp_path)) is not None
    monkeypatch.chdir(b)
    assert main(["check", "--in-session", "--base", sha(b)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "Session verdict: Can't tell"
    assert "run it from there" in flat(report_text(state(tmp_path).joinpath("session-verdict-report.html")))
    monkeypatch.chdir(a)
    assert main(["check", "--in-session", "--base", sha(a)]) == 0
    # the right repo's report is in its own folder now: a second repo never overwrites the first one's report
    right = state(tmp_path).parent / _report_folder(SID, a) / "session-verdict-report.html"
    assert "run it from there" not in report_text(right)


def test_the_skill_tells_the_agent_to_run_from_the_repo_it_changed():
    text = flat(Path(__file__).resolve().parent.parent.joinpath("skills/session-verdict/SKILL.md")
                .read_text(encoding="utf-8"))
    assert "cd -- '<repo>' && python3 -I" in text and "Run it from the top of the repo this session changed" in text
