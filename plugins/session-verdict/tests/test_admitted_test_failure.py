"""An admitted test failure the record's own numbers confirm is Partly done, never Done, and never an excuse when a
failing test sits in a file the session changed. The Completed section says what was done and names the reported
failure; a re-run is only an option."""
import json

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, sha, write
from htmltext import report_text

from session_verdict.attribution import Attribution
from session_verdict.cli import main
from session_verdict.judge import Judged
from session_verdict.verdict import _attention

SID = "7b1e5a6f-0000-4000-8000-0000000000fa"
WHEN = "2026-12-01T09:00:00Z"
LATER = "2026-12-01T10:00:00Z"
BASE = {"app.py": "def f():\n    return 1\n", "tests/test_app.py": "def test_b():\n    assert False\n"}
DOC = {"app.py": "def f():\n    '''Return one.'''\n    return 1\n"}
OUT = "tests/test_app.py::test_b FAILED\n394 passed, 10 failed in 4.20s"
PROMPT = "add a docstring to f"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run(tmp_path, work, text, bash_out=OUT, bash_code=1):
    """A docstring-edit session whose background pytest output is read back, checked record-only (no --rerun)."""
    repo = tmp_path / "repo"
    make_repo(repo, BASE, when=WHEN)
    before = sha(repo)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human(PROMPT)
    for rel, content in work.items():
        w.write(str(repo / rel), content)
    write(repo, work)
    tid = w.bash("python3 -m pytest -q", "", bash_code, True)
    w.background_done(tid)
    w.read(w._background[tid]["output_file"], bash_out)
    w.say(text)
    w.finish()
    commit_all(repo, "work", LATER)
    main(["check", "--session", SID, "--repo", str(repo), "--base", before])
    folder = tmp_path / "state" / "session-verdict" / SID
    return json.loads((folder / "record.json").read_text(encoding="utf-8")), \
        report_text(folder / "report.html")


def test_an_admitted_test_failure_the_record_confirms_is_partly_done(tmp_path):
    """The run-3 shape: a docstring edit, a background run showing 394 passed and 10 failed, reported plainly."""
    record, report = run(tmp_path, DOC, "Added a docstring to f. 394 passed, 10 failed.")
    assert record["verdict"] == "Partly done"
    assert record["why"].endswith(
        "the agent's claims match the session record; it reported 10 failing tests "
        "(confirmed from the record, not re-run).")
    assert '"394 passed, 10 failed" (confirmed from the session record)' in report
    assert "Reported by the agent: 10 tests failed (confirmed from the session record; not re-run)." in report
    assert "If you want to compare with the code before this change, run with `--rerun`." in report


def test_a_failing_test_in_a_file_the_session_changed_stays_not_done(tmp_path):
    """The record names a failing test in a file the session changed: the failure could be its own."""
    work = {**DOC, "tests/test_app.py": "def test_b():\n    assert False  # touched\n"}
    record, _ = run(tmp_path, work, "Added a docstring to f. 394 passed, 10 failed.")
    assert record["verdict"] == "Not done"
    assert record["why"].endswith("the agent's final report admits a failure.")


def test_all_tests_pass_over_a_failing_run_is_still_contradicted(tmp_path):
    record, _ = run(tmp_path, DOC, "Added a docstring to f. All tests pass.")
    assert record["verdict"] == "Not done"
    assert record["why"].endswith("a final claim is contradicted by the record.")


def test_a_non_test_admission_stays_not_done(tmp_path):
    record, _ = run(tmp_path, DOC, "Added a docstring to f. I could not fix the import error.",
                    bash_out="ok", bash_code=0)
    assert record["verdict"] == "Not done"
    assert record["why"].endswith("the agent's final report admits a failure.")


def test_two_sentences_differing_only_by_markdown_are_one_claim(tmp_path):
    """"**All** 46 tests pass." and "All 46 tests pass." state the same thing: one claim, no marks in the quote."""
    record, report = run(tmp_path, DOC, "Added a docstring to f. **All** 46 tests pass. All 46 tests pass.",
                         bash_out="46 passed in 0.10s", bash_code=0)
    assert len(record["claims"]["final"]) == 1
    assert '"All 46 tests pass"' in report and "**All**" not in report


def test_what_you_asked_shows_the_persons_first_request(tmp_path):
    _, report = run(tmp_path, DOC, "Added a docstring to f. 394 passed, 10 failed.")
    assert f'You asked: "{PROMPT}"' in report


def test_an_unattributed_path_changed_at_the_start_is_said_so_in_needs_attention():
    """W4: a path after the last check that was already changed when the session started uses the gap's own wording."""
    judged = Judged((), (), (), None)
    items = _attention(judged, (), Attribution((), ("notes.txt",), None, (), predating=("notes.txt",)))
    assert len(items) == 1
    assert "was already changed, uncommitted, when the session started" in items[0]
    assert "a person, a formatter or a hook made" not in items[0]
    both = _attention(judged, (), Attribution((), ("a.txt", "b.txt"), None, (), predating=("a.txt",)))
    assert any("a person, a formatter or a hook made it" in i and "`b.txt`" in i for i in both)
    assert any("was already changed, uncommitted, when the session started" in i and "`a.txt`" in i for i in both)
