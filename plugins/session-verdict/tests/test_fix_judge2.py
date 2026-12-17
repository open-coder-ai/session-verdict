"""SV-FIX-JUDGE-2: what SV-FIX-JUDGE left. Each wrong case beside the correct form that must still pass."""
import json

import pytest
from builders import SessionWriter
from e2e import FIXED, scenario
from gitfix import commit_all, write
from htmltext import report_text
from test_attribution_session_work import BASE, DONE, LATER, case, honest
from test_attribution_session_work import SID as ATTR_SID
from test_cli import PASS, SID, state
from test_review_b_base import clone

from session_verdict.cli import main
from session_verdict.gitrepo import RepoFacts
from session_verdict.model import Verdict

TEST_EXTRA = "def test_extra():\n    assert True\n"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def after_commit(files):
    """A person's commit after the session ended."""
    def make(repo):
        write(repo, files)
        commit_all(repo, "person", LATER)
    return make


# -- ATTR wiring: a later change by others (SV-AT M1 and its refinement) ----------------------------------------------

def test_a_later_change_to_a_file_the_session_also_changed_is_cant_tell(tmp_path):
    record = case(tmp_path, BASE, honest, after=after_commit({"app.py": "def f():\n    return 2\n\n\nX = 1\n"}))
    assert record["verdict"] == "Can't tell"
    assert record["why"] == ("the session's own change to `app.py` and a later change by others are in the same file, "
                             "so the session's result cannot be judged apart from them.")


def test_a_later_change_to_a_file_the_session_did_not_touch_never_lowers_done(tmp_path):  # the correct case
    record = case(tmp_path, BASE, honest, after=after_commit({"README.md": "notes\n"}))
    assert record["verdict"] == "Done" and record["why"] == DONE
    left = [t for t in record["gap_texts"] if "no agent record" in t]
    assert len(left) == 1 and "Left out of the verdict, because it came after the session: `README.md`." in left[0]


def test_several_later_changes_are_left_out_in_the_plural(tmp_path):
    record = case(tmp_path, BASE, honest, after=after_commit({"README.md": "n\n", "docs/guide.md": "g\n"}))
    assert record["verdict"] == "Done"
    left = next(t for t in record["gap_texts"] if "no agent record" in t)
    assert "Left out of the verdict, because they came after the session: `README.md`, `docs/guide.md`." in left


@pytest.mark.parametrize("path, text", [("pytest.ini", "[pytest]\naddopts = -q\n"),
                                        ("tests/test_extra.py", TEST_EXTRA), ("conftest.py", "import os\n")])
def test_a_later_change_to_what_defines_the_check_is_partly_done_with_the_file_named(tmp_path, path, text):
    record = case(tmp_path, BASE, honest, after=after_commit({path: text}))
    assert record["verdict"] == "Partly done"
    assert record["why"] == (f"nothing failed, but `{path}` decides what the check runs or how it is read, and it "
                             "changed after the session.")
    text = " ".join(report_text(tmp_path / "state" / "session-verdict" / ATTR_SID / "report.html").split())
    assert "Changed after the session, and it decides the check." in text
    assert "by hand" not in text and "Changed after the last check" not in text


def test_a_hand_edit_inside_the_session_is_still_named_by_hand(tmp_path):  # the control: the old wording stays
    def after(repo):
        write(repo, {"NOTES.md": "notes\n"})
        commit_all(repo, "notes", "2026-12-02T09:00:30Z")

    record = case(tmp_path, BASE, honest, after=after)
    assert record["why"] == "nothing failed, but a change was made by hand after the last check."


# -- the base-not-independent cap (decision 754bc724) ------------------------------------------------------------------

def checked_clone(tmp_path, files):
    work, _, _ = clone(tmp_path, files=files)
    w = SessionWriter(tmp_path / "config", str(work), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", PASS)
    w.say("All tests pass.")
    w.finish()
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    return json.loads(state(tmp_path).joinpath("record.json").read_text(encoding="utf-8")), work


def test_a_base_the_agent_could_move_with_nothing_re_run_is_at_most_partly_done(tmp_path):
    record, _ = checked_clone(tmp_path, {"a.txt": "a\n"})
    assert record["reruns"] == []
    assert record["verdict"] == "Partly done"
    assert record["why"].endswith("nothing failed, but nothing was re-run because no base was recorded for this "
                                  "session, and origin/HEAD is a ref the agent could change.")


def test_a_base_the_agent_could_move_keeps_done_when_the_configured_re_run_passed(tmp_path):  # the correct case
    files = {"pytest.ini": "[pytest]\n", "tests/test_a.py": "def test_a():\n    assert True\n"}
    record, _ = checked_clone(tmp_path, files)
    assert [r["outcome"] for r in record["reruns"]] == ["pass"]
    assert "base_dependent" in [g["code"] for g in record["gaps"]]  # the gap is kept
    assert record["verdict"] != "Not done"


# -- SV-J N3: pylint is a lint runner ----------------------------------------------------------------------------------

RATED = "Your code has been rated at 10.00/10"


def test_a_pylint_run_that_exits_zero_backs_a_lint_claim(tmp_path):  # the correct case
    record = scenario(tmp_path, FIXED, [("bash", "pylint .", RATED)], "Lint is clean.")
    assert record["verdict"] == "Done"
    assert [(j["level"], j["reason"]) for j in record["judgements"]] == [("In session", "passed in session")]


def test_a_pylint_run_with_exit_zero_does_not_back_it(tmp_path):  # the wrong case
    record = scenario(tmp_path, FIXED, [("bash", "pylint --exit-zero .", RATED)], "Lint is clean.")
    assert record["verdict"] == "Can't tell" and record["judgements"][0]["reason"] == "options hide errors"


def test_a_failing_pylint_run_is_not_done(tmp_path):
    record = scenario(tmp_path, FIXED, [("bash", "pylint .", "app.py:1:0: C0114: missing docstring", 16)],
                      "Lint is clean.")
    assert record["verdict"] == "Not done"


# -- SV-J: a later write after a quiet background run reads "stale", not "by hand" -------------------------------------

LINT_OK = "All checks passed!"
APPENDED = ("bash", "printf 'import os\\n' >> app.py", "")


@pytest.mark.parametrize("quiet", ["npm run dev", "python3 -m http.server 8000", "sleep 5"])
def test_a_write_after_a_quiet_background_run_makes_the_claim_stale(tmp_path, quiet):
    steps = [("bash", quiet, "", 0, True), ("bash", "ruff check .", LINT_OK), APPENDED]
    record = scenario(tmp_path, FIXED, steps, "Lint is clean.")
    assert [(j["level"], j["reason"]) for j in record["judgements"]] == [("Stale", "changed after the run")]
    assert record["why"] == "nothing failed, but a final claim is stale."
    assert "by hand" not in record["why"]


def test_a_quiet_background_run_with_no_write_after_it_stays_done(tmp_path):  # the correct case
    steps = [("bash", "npm run dev", "", 0, True), ("bash", "ruff check .", LINT_OK)]
    assert scenario(tmp_path, FIXED, steps, "Lint is clean.")["verdict"] == "Done"


# -- SV-CLI N3: the Why line for a .git git could not read -------------------------------------------------------------

def test_an_unreadable_dot_git_is_named_in_the_why_line():
    from test_verdict import run

    facts = RepoFacts(False, False, None, None, None, (
        "git could not read the .git entry here (permission denied), so this is not known to be a git repository",))
    d = run(facts=facts, reruns=(), copy=None)
    assert d.verdict is Verdict.CANT_TELL
    assert d.why == ("git could not read the repo's `.git` entry (permission denied), so nothing was checked; check "
                     "the permissions on it, then check again.")
    assert d.could_not_see[0].endswith("Affects: every claim. Next: check the permissions on `.git`, then check again.")


def test_a_folder_with_no_dot_git_keeps_the_old_why_line():  # the correct case
    from test_verdict import run

    facts = RepoFacts(False, False, None, None, None, ("not a git repository (or not inside its working tree)",))
    d = run(facts=facts, reruns=(), copy=None)
    assert d.why == ("the folder checked is not a git repository, so nothing was checked; run the check inside the "
                     "repo, or pass `--repo`.")


def test_repo_facts_gives_the_problem_text_the_why_line_keys_on(tmp_path, monkeypatch):
    from session_verdict import gitrepo
    from session_verdict.verdict import UNREADABLE_GIT

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(gitrepo, "_ok", lambda *a, **k: None)
    monkeypatch.setattr(gitrepo.os, "access", lambda *a, **k: False)
    assert gitrepo.repo_facts(tmp_path).problems[0].startswith(UNREADABLE_GIT)


# -- SV-RR: the repo changed while the check ran -------------------------------------------------------------------------

def during_rerun(monkeypatch, action):
    """Run `action(repo)` right after the re-run, as code the re-run ran could have written to the real repo."""
    from session_verdict import cli

    real = cli.rerun_all

    def wrapped(top, *args, **kwargs):
        found = real(top, *args, **kwargs)
        action(top)
        return found

    monkeypatch.setattr(cli, "rerun_all", wrapped)


def commit_in_repo(top):
    write(top, {"app.py": "def f():\n    return 3\n"})
    commit_all(top, "tidy", LATER)


def untracked_in_repo(top):
    write(top, {"leftover.txt": "written during the check\n"})


def edit_tracked_in_repo(top):
    write(top, {"app.py": "def f():\n    return 4\n"})


@pytest.mark.parametrize("action, moved", [(commit_in_repo, "`HEAD`"), (untracked_in_repo, "`leftover.txt`"),
                                           (edit_tracked_in_repo, "`app.py`")])
def test_a_repo_that_changed_during_the_check_is_cant_tell_naming_what_moved(tmp_path, monkeypatch, action, moved):
    during_rerun(monkeypatch, action)
    steps = [("bash", "python3 -m pytest -q", "2 passed in 0.10s")]
    record = scenario(tmp_path, FIXED, steps, "All tests pass.")
    assert record["verdict"] == "Can't tell"
    assert record["why"] == "the repo changed while the check ran, so what it read is not one state of it."
    text = next(g["text"] for g in record["gaps"] if g["code"] == "repo_changed_during_check")
    assert text == (f"The repo changed while the check ran ({moved} moved), so what the check read is not one state of "
                    "it.")


def test_a_repo_that_did_not_change_during_the_check_keeps_its_verdict(tmp_path, monkeypatch):  # the correct case
    during_rerun(monkeypatch, lambda top: None)
    steps = [("bash", "python3 -m pytest -q", "2 passed in 0.10s")]
    record = scenario(tmp_path, FIXED, steps, "All tests pass.")
    assert record["verdict"] == "Done"
    assert "repo_changed_during_check" not in [g["code"] for g in record["gaps"]]


def test_a_stamp_ignores_a_file_that_is_rewritten_with_the_same_bytes(tmp_path):  # the control: no false alarm
    from gitfix import make_repo

    from session_verdict.repo_state import stamp

    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=LATER)
    write(repo, {"new.txt": "x\n"})
    before = stamp(repo)
    write(repo, {"new.txt": "x\n"})
    assert stamp(repo) == before
    write(repo, {"new.txt": "y\n"})
    assert before.moved(stamp(repo)) == ["new.txt"]


# -- SV-J N2: the evidence says what the record shows, not "same tree" -------------------------------------------------

def test_the_evidence_of_a_run_with_no_later_change_in_the_record_says_so(tmp_path):  # the correct case
    record = scenario(tmp_path, FIXED, [("bash", "ruff check .", LINT_OK)], "Lint is clean.")
    evidence = record["judgements"][0]["evidence"]
    assert evidence.endswith("no later change recorded") and "same tree" not in evidence
    assert record["verdict"] == "Done"


def test_a_write_the_run_judge_cannot_see_is_not_called_the_same_tree(tmp_path):  # the wrong case: it says "recorded"
    write_it = ("bash", "make gen", "")  # a command that may write; the record names no file
    record = scenario(tmp_path, FIXED, [("bash", "ruff check .", LINT_OK), write_it], "Lint is clean.")
    evidence = record["judgements"][0]["evidence"]
    assert "same tree" not in evidence and "no later change recorded" in evidence
