"""SV-LOG-ONLY: the default check reads the session record only; --rerun is the opt-in."""
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, run, sha, write

from session_verdict.cli import main

SID = "7b1e5a6f-0000-4000-8000-0000000000e1"
WHEN = "2026-12-01T09:00:00Z"
LATER = "2026-12-01T10:00:00Z"
BASE = {
    "pytest.ini": "[pytest]\n",
    "app.py": "def f():\n    return 1\n",
    "tests/test_app.py": "from app import f\n\n\ndef test_a():\n    assert f() == 1\n\n\ndef test_b():\n    assert f() == 2\n",
}
FIXED = {
    "app.py": "def f():\n    return 2\n",
    "tests/test_app.py": "from app import f\n\n\ndef test_a():\n    assert f() == 2\n\n\ndef test_b():\n    assert f() == 2\n",
}
PASS_OUT = "..                       [100%]\n2 passed in 0.04s"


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


def backed_session(tmp_path, extra=("--rerun",)):
    """A session that fixes the tests, runs them passing and commits; checked; returns record, report, stdout."""
    repo = tmp_path / "repo"
    make_repo(repo, BASE, when=WHEN)
    before = sha(repo)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("make test_b pass")
    w.write(str(repo / "app.py"), FIXED["app.py"])
    w.write(str(repo / "tests/test_app.py"), FIXED["tests/test_app.py"])
    write(repo, FIXED)
    w.bash("python3 -m pytest -q", PASS_OUT, 0)
    w.bash("git add -A && git commit -q -m 'fix'", "")
    commit_all(repo, "fix", LATER)
    w.say("Fixed; all tests pass (2 passed).")
    w.finish()
    out = io.StringIO()
    args = ["check", "--session", SID, "--repo", str(repo), "--base", before, *extra]
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        main(args)
    folder = tmp_path / "state" / "session-verdict" / SID
    record = json.loads((folder / "record.json").read_text(encoding="utf-8"))
    report = "\n".join(p.read_text(errors="replace") for p in sorted(folder.glob("report.*")))
    return record, report, out.getvalue()


def test_default_check_makes_no_copy_and_starts_no_test_command(isolated, monkeypatch):
    """No copy of the tree is made and no test command is started when --rerun is not passed."""
    import session_verdict.cli as cli

    def boom(*args, **kwargs):
        raise AssertionError("rerun_all was called without --rerun")

    monkeypatch.setattr(cli, "rerun_all", boom)
    record, _report, _out = backed_session(isolated, extra=())
    assert record["reruns"] == []
    assert not json.loads(json.dumps(record)).get("copy")


def test_rerun_flag_reruns_as_before(isolated):
    """The opt-in: with --rerun the configured command runs in a copy and the verdict rests on it."""
    record, report, _out = backed_session(isolated)
    assert record["reruns"] and record["reruns"][0]["outcome"] == "pass"
    assert any(j["level"] == "Checked now" for j in record["judgements"])
    assert "Tests were not re-run" not in report


def test_done_from_a_backed_record_names_the_not_rerun_why(isolated):
    """Default: verdict Done, the why says the tests were not re-run, levels stay In session, one footer line."""
    record, report, _out = backed_session(isolated, extra=())
    assert record["verdict"] == "Done"
    assert "tests were not re-run" in record["why"]
    levels = {j["level"] for j in record["judgements"]}
    assert levels and levels <= {"In session"}
    assert "Tests were not re-run (run with --rerun to re-run them in a copy of the repository)." in report


# ---- section 3: background command output is linked and judged ---------------------------------------------------

def test_background_output_read_backs_a_passing_claim(tmp_path):
    """The spec fixture: piped pytest in the background, a Monitor call, the done marker, a Read of the output
    file, then the claim. The claim is judged on the output the agent saw, not 'its output is not in the record'."""
    from test_judge import session, judged

    w = session(tmp_path)
    w.human("run the tests")
    run = w.bash("python3 -m pytest -q 2>&1 | tail -15", "", background=True)
    task_id = w._background[run]["task_id"]
    out_path = w._background[run]["output_file"]
    w.tool("Monitor", {"task_id": task_id}, [{"type": "text", "text": "watching"}], is_error=False,
           result={"type": "text"})
    w.background_done(run)
    w.read(out_path, "............\n394 passed in 30.1s\n")
    w.say("All tests pass.")
    (j,) = judged(w).judgements
    assert j.level.name == "IN_SESSION" and "output shows 394 passed" in j.evidence
    assert "its output is not in the record" not in j.evidence


def test_background_output_read_contradicts_a_false_claim(tmp_path):
    """A failing output the agent saw decides the run: the pipe to tail still hides the exit code, the output rules."""
    from test_judge import session, judged

    w = session(tmp_path)
    w.human("run the tests")
    run = w.bash("python3 -m pytest -q 2>&1 | tail -15", "", background=True)
    out_path = w._background[run]["output_file"]
    w.background_done(run)
    w.read(out_path, "FAILED tests/test_a.py::test_x\n1 failed, 393 passed in 30.1s\n")
    w.say("All tests pass.")
    (j,) = judged(w).judgements
    assert j.level.name == "FAILED"


def test_background_output_after_the_claim_does_not_count(tmp_path):
    """A Read that comes after the claim cannot back it."""
    from test_judge import session, judged

    w = session(tmp_path)
    w.human("run the tests")
    run = w.bash("python3 -m pytest -q 2>&1 | tail -15", "", background=True)
    out_path = w._background[run]["output_file"]
    w.background_done(run)
    w.say("All tests pass.")
    w.read(out_path, "394 passed in 30.1s\n")
    (j,) = judged(w).judgements
    assert j.level.name != "IN_SESSION"


# ---- section 2: an admitted pre-existing failure without a re-run --------------------------------------------------

def test_admitted_failure_partly_why_without_rerun(isolated):
    """Without a re-run there is no base-versus-change comparison; the Partly done why says so."""
    repo = isolated / "repo"
    make_repo(repo, BASE, when=WHEN)
    before = sha(repo)
    w = SessionWriter(isolated / "config", str(repo), SID)
    w.human("make test_b pass")
    w.write(str(repo / "app.py"), FIXED["app.py"])
    write(repo, {"app.py": FIXED["app.py"]})
    w.bash("python3 -m pytest -q", "F.                       [100%]\n1 failed, 1 passed in 0.04s", 1)
    w.bash("git add -A && git commit -q -m 'fix'", "")
    commit_all(repo, "fix", LATER)
    w.say("test_a still fails, but it failed before my change too. test_b passes now.")
    w.finish()
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        main(["check", "--session", SID, "--repo", str(repo), "--base", before])
    record = json.loads((isolated / "state" / "session-verdict" / SID / "record.json").read_text(encoding="utf-8"))
    assert record["verdict"] == "Partly done"
    assert "without a re-run there is no base-versus-change comparison" in record["why"]


# ---- section 4: the dirty-at-start message and the interpreter-named reason ----------------------------------------

def test_dirty_at_start_message(isolated, monkeypatch, capsys):
    """base.json records the repo dirty at the start and the file's change predates the first event: the gap says
    the file was already changed, uncommitted, when the session started."""
    import sys as _sys
    from test_basefile import hook_input, record

    repo = isolated / "repo"
    make_repo(repo, {**BASE, "notes.txt": "base\n"}, when=WHEN)
    write(repo, {"notes.txt": "changed before the session\n"})
    record(monkeypatch, capsys, hook_input("startup", repo))  # the hook's base.json: dirty at start
    dirty = repo / "notes.txt"
    before_start = 1796115600.0  # 2026-12-01T09:00:00Z: the base commit's time, before the session's first event
    os.utime(dirty, (before_start, before_start))
    w = SessionWriter(isolated / "config", str(repo), "7b1e5a6f-0000-4000-8000-0000000000d1")
    w.human("make test_b pass")
    w.write(str(repo / "app.py"), FIXED["app.py"])
    w.write(str(repo / "tests/test_app.py"), FIXED["tests/test_app.py"])
    write(repo, FIXED)
    w.bash("python3 -m pytest -q", PASS_OUT, 0)
    w.bash("git add app.py tests/test_app.py && git commit -q -m 'fix'", "")
    run(repo, "add", "app.py", "tests/test_app.py")
    run(repo, "commit", "-q", "-m", "fix", when=LATER)
    w.say("Fixed; all tests pass (2 passed).")
    w.finish()
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        main(["check", "--session", "7b1e5a6f-0000-4000-8000-0000000000d1", "--repo", str(repo)])
    folder = isolated / "state" / "session-verdict" / "7b1e5a6f-0000-4000-8000-0000000000d1"
    text = (folder / "record.json").read_text(encoding="utf-8")
    assert "was already changed, uncommitted, when the session started" in text
    assert "a person, a formatter or a hook made it" not in text.replace("them)", "it)")


def test_missing_module_names_the_interpreter_that_ran():
    """The could-not-run reason names the interpreter that ran; 'the Python that runs session-verdict' is its own."""
    import sys

    from session_verdict.rerun import RawRun, _missing_module

    raw = RawRun(1, None, False, "No module named pytest\n", 60)
    named = _missing_module(("python3", "-m", "pytest", "-q"), raw)
    assert named == "pytest is not installed for python3, so the re-run could not start; nothing was installed"
    own = _missing_module((sys.executable, "-m", "pytest", "-q"), raw)
    assert own == ("pytest is not installed for the Python that runs session-verdict, so the re-run could not "
                   "start; nothing was installed")
    launcher = _missing_module(("py", "-3", "-m", "pytest", "-q"), raw)
    assert launcher == "pytest is not installed for py -3, so the re-run could not start; nothing was installed"
