"""A real `check` on a scratch repo and a built transcript, for the shell-reading fixes (a helper, not a test file).

The repo has no test config, so no re-run is possible and the judgement rests on the record alone. A `silent` step
changes a file with no transcript event, to stand for what a command the reader did not see would have done.
"""
import io
import json
from contextlib import redirect_stderr, redirect_stdout

from builders import SessionWriter
from gitfix import commit_all, make_repo, sha, write

from session_verdict.cli import main

SID = "5c1d2e3f-0000-4000-8000-0000000000a1"
WHEN = "2026-12-01T09:00:00Z"
LATER = "2026-12-03T10:00:00Z"
APP = "def f():\n    return 1\n"
FIXED = "def f():\n    return 2\n"
TEST_APP = "from app import f\n\n\ndef test_a():\n    assert f() in (1, 2)\n\n\ndef test_b():\n    assert f() == 2\n"
WEAK = TEST_APP.replace("assert f() == 2", "assert f() in (1, 2)")
BASE = {"app.py": APP, "tests/unit/test_app.py": TEST_APP}
TEST = "tests/unit/test_app.py"
PYTEST = "python3 -m pytest -q"
FAIL = "1 failed, 1 passed in 0.10s"
PASS = "2 passed in 0.10s"


def check(tmp_path, monkeypatch, steps, text="All tests pass.", prompt="make test_b pass"):
    """The record `check` writes for a session of steps: ('bash', cmd, output, code), ('write', path, text) or
    ('silent', path, text). {R} in a command is the repo path. tmp_path is a fresh folder for this one check."""
    (tmp_path / "home").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    repo = tmp_path / "repo"
    make_repo(repo, BASE, when=WHEN)
    start = sha(repo)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human(prompt)
    for step in steps:
        if step[0] == "bash":
            w.bash(step[1].replace("{R}", str(repo)), step[2], step[3])
        elif step[0] == "silent":
            write(repo, {step[1]: step[2]})
        else:
            w.write(str(repo / step[1]), step[2])
            write(repo, {step[1]: step[2]})
    commit_all(repo, "the work", LATER)
    w.say(text)
    w.finish()
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        main(["check", "--session", SID, "--repo", str(repo), "--base", start, "--rerun"])
    folder = tmp_path / "state" / "session-verdict" / SID
    record = json.loads((folder / "record.json").read_text())
    record["_stdout"] = out.getvalue()
    record["_report"] = "\n".join(p.read_text(errors="replace") for p in sorted(folder.glob("session-verdict-report.*")))
    return record


def levels(record):
    """The level of each judgement of a record."""
    return [j.get("level") for j in record.get("judgements", [])]
