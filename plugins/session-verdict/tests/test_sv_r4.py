"""SV-R4: say why a reopened or unrecorded session cannot be checked, and the SV-D13h wording."""
import json
import re

import pytest
from gitfix import no_recovery, sha
from htmltext import report_text
from test_cli import SID, done_session, isolated, repo_with, state  # noqa: F401
from test_recorded_base import AT, body, checked, codes, put, work

from session_verdict.cli import main
from session_verdict.model import Verdict

EARLIER = "0a1b2c3d-0000-4000-8000-000000000099"
REOPENED = "this session was reopened, so its earlier work cannot be re-checked here"
NEW_SESSION = "start a new session and name the earlier one"


def in_session(tmp_path, monkeypatch, capsys, repo):
    """Run `check --in-session` for the session in repo; return (the printed lines, record, one-line report)."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.chdir(repo)
    assert main(["check", "--in-session", "--rerun"]) == 0
    printed = capsys.readouterr().out
    record = json.loads(state(tmp_path).joinpath("record.json").read_text(encoding="utf-8"))
    return printed, record, " ".join(report_text(state(tmp_path).joinpath("report.html")).split())


def carry_earlier_id(path, earlier=EARLIER):
    """The transcript's first record, as a resumed session keeps it: with the earlier session's id."""
    lines = path.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["sessionId"] = earlier
    path.write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n", encoding="utf-8")


# (1) a reopened session is never Done

@pytest.mark.parametrize("source", ["resume", "clear", "compact"])
def test_an_in_session_check_with_a_late_base_is_cant_tell_and_says_the_session_was_reopened(
        tmp_path, monkeypatch, capsys, source):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base, source=source))
    done_session(tmp_path, repo)
    printed, record, text = in_session(tmp_path, monkeypatch, capsys, repo)
    assert printed.startswith(f"Session verdict: {Verdict.CANT_TELL.value}\n")
    why = next(line for line in printed.splitlines() if line.startswith("Why: "))
    assert REOPENED in why and NEW_SESSION in why and "Done" not in why
    assert record["verdict"] == Verdict.CANT_TELL.value and "session_reopened" in codes(record)
    assert f"`{source}` start" in text


def test_the_same_late_base_in_an_independent_check_is_unchanged(tmp_path):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base, source="resume"))
    record, _ = checked(tmp_path, repo)
    assert record["verdict"] == Verdict.DONE.value and "session_reopened" not in codes(record)


def test_an_in_session_check_with_a_startup_base_and_one_session_id_is_still_done(tmp_path, monkeypatch, capsys):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base))
    done_session(tmp_path, repo)
    printed, record, _ = in_session(tmp_path, monkeypatch, capsys, repo)
    assert printed.startswith("Session verdict: Done\n") and "session_reopened" not in codes(record)


def test_a_transcript_that_carries_an_earlier_session_id_is_cant_tell_even_with_a_startup_base(
        tmp_path, monkeypatch, capsys):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base))
    carry_earlier_id(done_session(tmp_path, repo))
    printed, record, text = in_session(tmp_path, monkeypatch, capsys, repo)
    assert printed.startswith("Session verdict: Can't tell\n")
    assert REOPENED in printed and NEW_SESSION in printed
    assert "session_reopened" in codes(record) and f"`{EARLIER}`" in text


def test_a_transcript_that_carries_an_earlier_session_id_with_no_record_is_cant_tell(tmp_path, monkeypatch, capsys):
    repo, _, _ = work(tmp_path)
    carry_earlier_id(done_session(tmp_path, repo))
    printed, record, _ = in_session(tmp_path, monkeypatch, capsys, repo)
    assert printed.startswith("Session verdict: Can't tell\n") and REOPENED in printed
    assert "base_not_recorded" in codes(record)


def test_a_failing_rerun_still_wins_over_the_reopened_reason(tmp_path, monkeypatch, capsys):
    from test_recorded_base import STRONG_FAIL

    repo, base, _ = work(tmp_path, setting=STRONG_FAIL)
    put(tmp_path, body(repo, base, source="resume"))
    done_session(tmp_path, repo)
    printed, _, _ = in_session(tmp_path, monkeypatch, capsys, repo)
    assert printed.startswith("Session verdict: Not done\n")


# (2) the hook's note is named

@pytest.mark.parametrize("note", ["cwd is not inside a git work tree", "the repo has no commits yet",
                                  "git did not finish before the deadline"])
def test_the_hooks_note_is_named_in_the_gap(tmp_path, note):
    repo, _, _ = work(tmp_path)
    put(tmp_path, {"schema": 1, "session_id": SID, "source": "startup", "at": AT, "repos": [], "note": note,
                   "cwd": str(repo), "transcript_path": None})
    record, _ = checked(tmp_path, repo)
    refused = next(g["text"] for g in record["gaps"] if g["code"] == "base_record_refused")
    assert f"The hook's note: {note}." in refused


@pytest.mark.parametrize("note", ["cwd is not inside a git work tree", "the repo has no commits yet",
                                  "git did not finish before the deadline"])
def test_the_hooks_note_is_named_in_the_why_line(tmp_path, note):
    from test_review_r5c import marker_remote

    repo = marker_remote(tmp_path)[0]
    put(tmp_path, {"schema": 1, "session_id": SID, "source": "startup", "at": AT, "repos": [], "note": note})
    record, _ = checked(tmp_path, repo)
    assert record["verdict"] == Verdict.PARTLY.value
    assert record["why"].endswith(f"nothing was re-run because the hook recorded no base for this session ({note}), "
                                  "and origin/HEAD is a ref the agent could change.")


def test_a_record_with_no_note_gets_no_note_text(tmp_path):
    repo, _, _ = work(tmp_path)
    put(tmp_path, {"schema": 1, "session_id": SID, "source": "startup", "at": AT, "repos": []})
    record, _ = checked(tmp_path, repo)
    refused = next(g["text"] for g in record["gaps"] if g["code"] == "base_record_refused")
    assert "The hook's note" not in refused


# (3) SV-D13h

def remote_repo(tmp_path):
    """A clone whose origin/HEAD is set, so the default base gives a no-rerun Partly done."""
    from test_review_r5c import marker_remote

    return marker_remote(tmp_path)[0]


def test_the_no_record_partly_done_why_names_the_missing_record_not_independence(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    work_dir = remote_repo(tmp_path)
    record, _ = checked(tmp_path, work_dir)
    assert record["verdict"] == Verdict.PARTLY.value
    assert record["why"].endswith("nothing was re-run because no base was recorded for this session, and origin/HEAD "
                                  "is a ref the agent could change.")
    assert "not independent" not in record["why"]


def test_a_refused_record_partly_done_why_says_so(tmp_path):
    work_dir = remote_repo(tmp_path)
    put(tmp_path, {"schema": 1, "session_id": SID, "source": "startup", "at": AT, "repos": []})
    record, _ = checked(tmp_path, work_dir)
    assert record["verdict"] == Verdict.PARTLY.value
    assert "because the recorded base was refused, and origin/HEAD is a ref the agent could change." in record["why"]


def test_a_typed_ref_partly_done_why_says_the_ref_can_change(tmp_path):
    work_dir = remote_repo(tmp_path)
    done_session(tmp_path, work_dir)
    assert main(["check", "--session", SID, "--repo", str(work_dir), "--base", "origin/main", "--rerun"]) == 0
    record = json.loads(state(tmp_path).joinpath("record.json").read_text(encoding="utf-8"))
    assert record["verdict"] == Verdict.PARTLY.value  # decision 754bc724: nothing was re-run from a movable base
    assert record["why"].endswith("because the base is a ref the agent could change.")


def test_the_footer_never_prints_run_independently_beside_a_not_independent_base(tmp_path):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base))
    _, text = checked(tmp_path, repo)
    footer = text.split(" | base ")[1].split("Report schema")[0]
    assert "recorded by the hook" in footer and "not independent" in footer
    assert "run independently" not in footer and "run outside the session" in footer


def test_a_typed_commit_id_keeps_run_independently(tmp_path):
    repo, base, _ = work(tmp_path)
    done_session(tmp_path, repo)
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", base, "--rerun"]) == 0
    text = " ".join(report_text(state(tmp_path).joinpath("report.html")).split())
    assert f"| base {base[:7]} (from `--base`) | run independently" in text


def test_the_no_record_line_names_the_repo_top(tmp_path):
    import os

    repo, _, _ = work(tmp_path)
    record, _ = checked(tmp_path, repo)
    line = next(g["text"] for g in record["gaps"] if g["code"] == "base_not_recorded")
    assert f"No base was recorded for this session in `{os.path.realpath(repo)}`." in line


# (4) the no-session line carries SV-R1's advice

def test_the_no_session_line_carries_the_worktree_and_cleanup_advice(tmp_path, capsys):
    repo = repo_with(tmp_path)
    assert main(["check", "--repo", str(repo), "--base", sha(repo)]) == 0
    capsys.readouterr()
    report = " ".join(report_text(tmp_path.joinpath("state", "session-verdict", "no-session", "report.html")).split())
    line = re.search(r"No session was given, and none was found for this repo\..*?Affects: every claim", report).group()
    assert "`--repo <worktree path>`" in line and "transcript file path" in line
    assert "deletes transcripts after 30 days" in line and "cleanupPeriodDays" in line


# the reference describes each new Why

def test_the_reference_describes_each_new_why():
    from pathlib import Path

    text = " ".join((Path(__file__).resolve().parents[3] / "docs" / "reference.md").read_text(encoding="utf-8").split())
    for phrase in (REOPENED, NEW_SESSION, "session_reopened",
                   ("nothing was re-run because no base was recorded for this session, and origin/HEAD is a ref the "
                    "agent could change"),
                   "because the hook recorded no base for this session (<note>)",
                   "because the recorded base was refused, and origin/HEAD is a ref the agent could change",
                   "because the base is a ref the agent could change",
                   "The hook's note: <note>.", "No base was recorded for this session in `<top>`.",
                   "run outside the session", "`--repo <worktree path>`", "30 days by default"):
        assert phrase in text, phrase
