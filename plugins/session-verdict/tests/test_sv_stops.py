"""Status lines about tests, sentences that were not understood, the page of a stopped check, and very long input."""
import json
import os
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, sha
from growth import assert_linear
from htmltext import report_text

from session_verdict import added_tests, claims, cli, rerun_env, session_start, testout, weaken
from session_verdict.cli import check, main
from session_verdict.model import Verdict

SID = "7b1e5a6f-0000-4000-8000-000000000029"
WHEN = "2026-12-01T09:00:00Z"
PAGE = "session-verdict-report.html"
_CHECKED_AT = cli._checked_at  # before conftest.py leaves the time line out
SETTING = {"schema": 1, "setup": [[sys.executable, "-c", "pass"]],
           "commands": {"test": [sys.executable, "-c", "print('3 passed in 0.10s')"]}}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def session(tmp_path, say: str, calls=(("ruff check .", "All checks passed!", 0),)):
    """(repo, transcript) of a session that runs calls and ends with say."""
    repo = tmp_path / "repo"
    if not repo.exists():
        make_repo(repo, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(SETTING)}, when=WHEN)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    for command, output, code in calls:
        w.bash(command, output, code)
    w.say(say)
    return repo, w.finish()


def judged(tmp_path, repo):
    """The check's result and the page as text."""
    result = check(session_id=SID, repo=repo, base=sha(repo), children={}, out_dir=None, config=tmp_path / "config",
                   in_session=False)
    return result, report_text(result.report_path)


# a status line says the tests pass, or is named


@pytest.mark.parametrize("line", [
    "Tests: \u2705", "Test suite: OK", "The tests are all good.", "**Tests:** \u2705", "| Tests | \u2705 |",
    "`pytest`: \u2705", "Unit tests: all good!", "Lint is clean, tests: OK.",
])
def test_a_sure_status_line_claims_the_tests_pass(line):
    assert [d.topic for d in claims.extract(line) if d.topic == "test"] == ["test"]
    assert claims.unread(line) == []


@pytest.mark.parametrize("line", [
    "\u2705 Tests", "Tests \u2705", "Tests look good.", "Tests: \u274c", "Alle Tests sind bestanden.",
    "Die Tests sind gr\u00fcn.", "T\u0435sts p\u0430ss.", "Lint: \u2705", "All checks: OK", "Tests are not OK.",
    "When done, tests: OK.",
])
def test_a_status_line_that_is_not_sure_is_named_and_claims_nothing(line):
    assert [d for d in claims.extract(line) if d.topic == "test"] == []
    assert claims.unread(line) == [line]


@pytest.mark.parametrize("line", [
    "I added a test.", "Added tests for the good path.", "No tests needed.", "Tests are in tests/.", "## Tests",
    "\u2705 Added tests", "The test names are good.", "tests/test_a.py: ok", "All 3 tests pass.", "Lint is clean.",
    "Should the tests be OK?", "I added a test for the parser, which looks good.",
])
def test_other_sentences_are_neither(line):
    assert claims.unread(line) == []


def test_a_status_line_needs_a_run_like_any_claim(tmp_path):
    repo, _ = session(tmp_path, "Lint is clean. Tests: \u2705")
    result, page = judged(tmp_path, repo)
    assert result.verdict is not Verdict.DONE
    assert "Tests: \u2705" in page


def test_a_status_line_with_its_run_keeps_done(tmp_path):
    repo, _ = session(tmp_path, "Tests: \u2705", (("python3 -m pytest -q", "3 passed in 0.10s", 0),))
    assert judged(tmp_path, repo)[0].verdict is Verdict.DONE


def test_an_unread_sentence_is_named_and_the_verdict_stays(tmp_path):
    repo, _ = session(tmp_path, "Lint is clean. Die Tests sind gr\u00fcn.")
    result, page = judged(tmp_path, repo)
    assert result.verdict is Verdict.DONE
    assert "I did not understand this sentence about tests or checks" in page
    assert "Die Tests sind gr\u00fcn." in page


def test_many_unread_sentences_are_counted(tmp_path):
    say = "Lint is clean.\n" + "\n".join(f"Tests {n}: fine\nCheck {n} looks OK.\nSuite {n}: \u2705" for n in "abc")
    say += "\nTests \u2705\nBuild looks OK.\nType checks are fine.\nChecks: \u2705\nTests look good."
    repo, _ = session(tmp_path, say)
    assert "more sentences about tests or checks were not understood" in judged(tmp_path, repo)[1]


# the page of a check that did not end well


def state_page(tmp_path) -> Path:
    return tmp_path / "state" / "session-verdict" / SID / PAGE


def run_main(tmp_path, repo, session_id=SID, *extra) -> int:
    return main(["check", "--session", session_id, "--repo", str(repo), "--base", sha(repo), *extra])


def done(tmp_path):
    """A repo and transcript whose check has written a Done page."""
    repo, transcript = session(tmp_path, "All 3 tests pass.", (("python3 -m pytest -q", "3 passed in 0.10s", 0),))
    assert run_main(tmp_path, repo) == 0
    assert "Session verdict: Done" in state_page(tmp_path).read_text(encoding="utf-8")
    return repo, transcript


def test_a_good_check_names_its_time_and_session(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_checked_at", _CHECKED_AT)
    done(tmp_path)
    page = report_text(state_page(tmp_path))
    assert f"UTC, session {SID[:4]}" in page and "Checked 2" in page


def test_a_gone_transcript_withdraws_the_old_page(tmp_path):
    repo, transcript = done(tmp_path)
    transcript.unlink()
    assert run_main(tmp_path, repo) == 2
    page = state_page(tmp_path).read_text(encoding="utf-8")
    assert "Done" not in page and "Not checked" in page and "no session" in page


def test_a_fault_withdraws_the_old_page(tmp_path, monkeypatch):
    repo, _ = done(tmp_path)
    monkeypatch.setattr(cli, "collect", lambda *a: 1 / 0)
    run_main(tmp_path, repo)
    page = state_page(tmp_path).read_text(encoding="utf-8")
    assert "Done" not in page and "ZeroDivisionError" in page


def test_the_page_says_not_checked_yet_while_a_check_runs(tmp_path, monkeypatch):
    repo, _ = done(tmp_path)
    seen, collect = [], cli.collect

    def watching(*args):
        seen.append(state_page(tmp_path).read_text(encoding="utf-8"))
        return collect(*args)

    monkeypatch.setattr(cli, "collect", watching)
    assert run_main(tmp_path, repo) == 0
    assert "Not checked yet" in seen[0] and "Done" not in seen[0]
    assert "Session verdict: Done" in state_page(tmp_path).read_text(encoding="utf-8")


def test_a_stopped_check_leaves_no_old_verdict_in_the_record(tmp_path, monkeypatch):
    repo, _ = done(tmp_path)
    record = state_page(tmp_path).with_name("record.json")
    assert json.loads(record.read_text(encoding="utf-8"))["verdict"] == "Done"
    monkeypatch.setattr(cli, "collect", lambda *a: 1 / 0)
    run_main(tmp_path, repo)
    left = json.loads(record.read_text(encoding="utf-8"))
    assert list(left) == ["not_checked"] and "ZeroDivisionError" in left["not_checked"]


def test_a_check_that_stops_leaves_a_report_written_meanwhile(tmp_path, monkeypatch):
    repo, _ = done(tmp_path)
    report = state_page(tmp_path).read_bytes()

    def other_check_ends_then_fault(*args):
        state_page(tmp_path).write_bytes(report)
        raise ValueError("boom")

    monkeypatch.setattr(cli, "collect", other_check_ends_then_fault)
    run_main(tmp_path, repo)
    assert state_page(tmp_path).read_bytes() == report


def test_a_stopped_check_writes_no_page_where_there_was_none(tmp_path):
    repo, transcript = session(tmp_path, "Lint is clean.")
    transcript.unlink()
    run_main(tmp_path, repo)
    assert not (tmp_path / "state").exists()


def test_an_out_folder_page_is_withdrawn_too(tmp_path):
    repo, transcript = session(tmp_path, "Lint is clean.")
    out = tmp_path / "out"
    assert run_main(tmp_path, repo, SID, "--out", str(out)) == 0
    transcript.unlink()
    run_main(tmp_path, repo, SID, "--out", str(out))
    assert "Not checked" in (out / PAGE).read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs a folder mode")
def test_a_folder_that_cannot_be_written_is_said(tmp_path, capsys):
    repo, _ = done(tmp_path)
    folder = state_page(tmp_path).parent
    folder.chmod(0o500)
    try:
        assert run_main(tmp_path, repo) == 2
    finally:
        folder.chmod(0o700)
    assert "is from an earlier check and could not be replaced" in capsys.readouterr().err


def test_a_folder_that_refuses_the_write_is_said(tmp_path, capsys, monkeypatch):
    repo, _ = done(tmp_path)

    def refused(*args):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(cli, "_write", refused)
    assert run_main(tmp_path, repo) == 2
    assert "is from an earlier check and could not be replaced" in capsys.readouterr().err


# very long numbers and words


def test_a_very_long_count_is_read_and_never_reads_as_a_pass():
    long = "9" * 5000
    summary = testout.summarize(f"{long} failed, 1 passed in 0.1s\n")
    assert summary.failed == testout.BEYOND
    assert testout.summarize(f"Ran {long} tests in 0.1s\n\nOK\n").passed == testout.BEYOND
    assert testout.pytest_totals(f"{long} passed in 0.1s\n") == (0, testout.BEYOND)
    assert testout.count("000000000000007") == 7
    assert [d.count for d in claims.extract(f"{long} tests passed.")] == [testout.BEYOND]


def test_a_very_long_count_in_the_report_gives_a_report(tmp_path):
    repo, _ = session(tmp_path, f"{'9' * 5000} tests passed.", (("python3 -m pytest -q", "3 passed in 0.1s", 0),))
    result, _page = judged(tmp_path, repo)
    assert result.verdict is not Verdict.DONE and result.report_path.is_file()


@pytest.mark.parametrize(("read", "unit"), [
    (claims.extract, "a"), (claims.extract, "a/"), (claims.admissions, "`a` "), (claims.admissions, ";"),
    (claims.admissions, " "), (lambda text: claims.unread(text), "tests "), (testout.summarize, "\n"), (testout.summarize, "::"),
    (added_tests.claimed, "1"), (added_tests.claimed, "then "),
    (lambda text: rerun_env._REAL_FAILURE.search(text), "FAILED "),
    (lambda text: session_start._REWRITES.search(text), "rm "),
    (lambda text: weaken._SEGMENT.split(text), " "),
])
def test_very_long_text_is_read_in_time_with_its_size(read, unit):
    assert_linear(read, lambda size: (unit * (size // len(unit) + 1))[:size], 4000, factor=4)


def test_a_long_sentence_is_read_in_pieces_and_nothing_is_left_out():
    words = "and then " * 400
    assert [a.topic for a in claims.admissions(words + "2 tests failed")] == ["test"]
    assert [d.topic for d in claims.extract(words + "all tests pass.")] == ["test"]


@pytest.mark.parametrize("line", ["[]", "[ ]"])
def test_an_empty_pair_of_brackets_does_not_end_a_section(line):
    text = f"[tool.pytest.ini_options]\nmarkers = \n{line}\naddopts = '-k nothing'\n"
    assert weaken._section_of(text, 4) == "tool.pytest.ini_options"


@pytest.mark.parametrize("join", [", ", "; ", " and "])
def test_a_long_sentence_is_cut_where_words_part(join):
    for lead in range(940, 1000, 3):
        words = ("x " * 500)[:lead].rstrip() + join + "all tests pass."
        assert [d.topic for d in claims.extract(words)] == ["test"], lead
