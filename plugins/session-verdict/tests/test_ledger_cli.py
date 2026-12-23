"""The ledger end to end: a check shows it in session-verdict-report.html, and no verdict or printed line differs because of it."""
from pathlib import Path

from htmltext import report_text
from test_cli import SID, SID2, isolated, repo_with, session, state  # noqa: F401 - isolated is an autouse fixture

from session_verdict.cli import main


def checked(tmp_path, capsys, sid, body, extra=()):
    """Run a check of a session whose final report is body; (the printed lines, the report's text)."""
    from gitfix import sha  # local: the helper module is a test module of this folder
    repo = repo_with(tmp_path, name=f"repo-{sid[:4]}")
    w = session(tmp_path, repo, sid)
    for command, output in extra:
        w.bash(command, output)
    w.say(body)
    w.finish()
    assert main(["check", "--session", sid, "--repo", str(repo), "--base", sha(repo)]) == 0
    lines = capsys.readouterr().out.splitlines()
    return lines, report_text(Path(state(tmp_path, sid) / "session-verdict-report.html"))


def test_a_claimed_action_is_listed_and_changes_no_printed_line(tmp_path, capsys):
    """The same session with and without action sentences prints the same verdict and Why; only the page gains a section."""
    steps = [("git push origin work", "")]
    plain, page = checked(tmp_path, capsys, SID, "All 3 tests pass.", steps)
    claimed, page2 = checked(tmp_path, capsys, SID2, "All 3 tests pass. Pushed the branch. Wrote notes.md.", steps)
    assert plain[:2] == claimed[:2] and "Actions claimed" not in page
    assert "Actions claimed (2)" in page2 and "does not show" not in page2
    assert "Pushed the branch" in page2 and "Seen in the session" in page2 and "not counted as missing" in page2
    assert "They do not change the verdict" in page2


def test_a_session_with_no_action_claim_has_no_section(tmp_path, capsys):
    """Nothing claimed in the strict form, nothing added."""
    _, page = checked(tmp_path, capsys, SID, "All 3 tests pass. Added tests for both.")
    assert "Actions claimed" not in page
