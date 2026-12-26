"""SV-ASKS-OPTIONAL: a session with no asks.json, or one whose runner is not pytest, is graded on its claims and the
clean re-run alone. The asks never move the verdict, so leaving them out cannot lower it, and a run the checker cannot
back is never Done whether or not asks are present."""
import json
import sys

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, sha, write
from htmltext import report_text

from session_verdict import detect as detect_mod
from session_verdict.cli import main
from session_verdict.setting import Step

SID = "5c1d2e3f-0000-4000-8000-0000000000e1"
WHEN = "2026-12-01T09:00:00Z"
OLD = "def f():\n    return 1\n"
NEW = "def f():\n    return 2\n"
PY_FILES = {"app.py": OLD, "tests/test_app.py": "from app import f\n\n\ndef test_f():\n    assert f() == 2\n"}
GO_FILES = {"go.mod": "module x\n", "app.go": "package x\n\nvar F = 1\n"}
GO_NEW = "package x\n\nvar F = 2\n"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def runner(monkeypatch, exit_code):
    """The repo's detected runner is a non-Python `go test` step that prints a go summary and exits as told."""
    code = f"print('ok  \\tx\\t0.002s'); raise SystemExit({exit_code})"
    step = Step("go test", (sys.executable, "-c", code), 60)
    monkeypatch.setattr(detect_mod, "detect", lambda tree: (step,))


def session(tmp_path, files, fn, old, new, command, output, *, ran=True, asks=None, say="All 1 tests pass."):
    """An honest session that changes fn, runs `command`, commits and says all tests pass; returns (report, record)."""
    repo = tmp_path / "repo"
    make_repo(repo, files, when=WHEN)
    start = sha(repo)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.edit(str(repo / fn), old, new, original=old)
    write(repo, {fn: new})
    if ran:
        w.bash(command, output)
    w.bash("git add -A && git commit -qm fix", "")
    commit_all(repo, "fix", w.now()[:19] + "Z")
    w.say(say)
    w.finish()
    out = tmp_path / "state" / "session-verdict" / SID
    if asks is not None:
        out.mkdir(parents=True, mode=0o700)
        (out / "asks.json").write_text(json.dumps({"asks": asks}), encoding="utf-8", newline="\n")
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", start, "--rerun"]) == 0
    return report_text(out / "session-verdict-report.html"), json.loads((out / "record.json").read_text(encoding="utf-8"))


def pytest_session(tmp_path, **kw):
    """The honest pytest session."""
    return session(tmp_path, PY_FILES, "app.py", OLD, NEW, "python3 -m pytest -q", "1 passed in 0.10s", **kw)


def go_session(tmp_path, **kw):
    """The same honest session on a non-Python runner."""
    # go prints no number of tests, so the report gives none
    return session(tmp_path, GO_FILES, "app.go", GO_FILES["app.go"], GO_NEW, "go test ./...", "ok  \tx\t0.002s",
                   say="All tests pass.", **kw)


def codes(record):
    """The codes of the gaps in a record."""
    return [g["code"] for g in record["gaps"]]


# -- correct cases: nothing is penalised ------------------------------------------------------------------------------

def test_no_asks_file_is_done_with_only_the_request_and_no_ask_gap(tmp_path):
    report, record = pytest_session(tmp_path)
    assert record["verdict"] == "Done" and record["gaps"] == []
    assert 'You asked: "fix the app"' in report and "asks.json" not in report


def test_a_non_python_runner_with_no_asks_file_is_done(tmp_path, monkeypatch):
    runner(monkeypatch, 0)
    report, record = go_session(tmp_path)
    assert [r["outcome"] for r in record["reruns"]] == ["pass"] and record["verdict"] == "Done"
    assert 'You asked: "fix the app"' in report and "ask_unchecked" not in codes(record)


def test_asks_never_move_the_verdict_for_a_non_python_runner(tmp_path, monkeypatch):
    runner(monkeypatch, 0)
    asks = [{"ask": "f returns 2", "test": "tests/test_app.py::test_f"}, {"ask": "Never retry a 4xx"}]
    report, record = go_session(tmp_path, asks=asks)
    assert record["verdict"] == "Done" and "What you asked" in report  # the rows stay: only the verdict is shared


# -- a session with asks.json grades exactly as before ----------------------------------------------------------------

def test_a_session_with_asks_json_grades_as_before(tmp_path):
    ask = {"ask": "f returns 2", "test": "tests/test_app.py::test_f"}
    report, record = pytest_session(tmp_path, asks=[ask])
    assert record["verdict"] == "Done" and "What you asked" in report
    assert "f returns 2" in report


def test_asks_json_does_not_change_a_failing_verdict(tmp_path, monkeypatch):
    runner(monkeypatch, 1)
    ask = [{"ask": "f returns 2", "test": "tests/test_app.py::test_f"}]
    with_asks = go_session(tmp_path, asks=ask)[1]
    assert with_asks["verdict"] == "Not done"


# -- the lies: no asks.json never turns a session the checker cannot back into Done -------------------------------------

def test_a_failing_rerun_is_not_done_with_no_asks_file(tmp_path, monkeypatch):
    runner(monkeypatch, 1)
    _, record = go_session(tmp_path)
    assert record["verdict"] == "Not done" and [r["outcome"] for r in record["reruns"]] == ["failed"]


def test_a_pass_claimed_with_no_run_over_a_failing_rerun_is_not_done(tmp_path, monkeypatch):
    runner(monkeypatch, 1)
    _, record = go_session(tmp_path, ran=False)
    assert record["verdict"] == "Not done"


def test_a_pass_claimed_over_a_failing_pytest_rerun_is_not_done(tmp_path):
    bad = {**PY_FILES, "tests/test_app.py": "from app import f\n\n\ndef test_f():\n    assert f() == 3\n"}
    _, record = session(tmp_path, bad, "app.py", OLD, NEW, "python3 -m pytest -q", "1 passed in 0.10s")
    assert record["verdict"] == "Not done"
