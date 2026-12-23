"""SV-D10: session-verdict-report.html is the only report, and the printed lines carry the reason."""
import hashlib
import re

import pytest
from gitfix import sha
from htmltext import report_text
from test_cli import SID, check_main, done_session, isolated, repo_with, state  # noqa: F401

from session_verdict.cli import _why_line, check, main
from session_verdict.model import Verdict
from session_verdict.report import MADE_BY

SECRET = "ghp_" + "s" * 36


def lines_of(capsys):
    return capsys.readouterr().out.split("\n")[:-1]


def test_a_check_prints_five_lines_and_writes_no_markdown_report(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    assert check_main(repo) == 0
    lines = lines_of(capsys)
    assert [line.split(":")[0] for line in lines] == ["Session verdict", "Why", "Report", "SHA-256", MADE_BY]
    assert lines[0] == "Session verdict: Done"
    assert lines[2] == f"Report: {state(tmp_path) / 'session-verdict-report.html'}"
    assert lines[3] == "SHA-256: " + hashlib.sha256((state(tmp_path) / "session-verdict-report.html").read_bytes()).hexdigest()
    assert sorted(p.name for p in state(tmp_path).iterdir()) == ["record.json", "run-info.json", "session-verdict-report.html"]


def test_the_why_line_is_the_reason_the_report_shows(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    assert check_main(repo) == 0
    why = lines_of(capsys)[1].removeprefix("Why: ")
    assert report_text(state(tmp_path) / "session-verdict-report.html").split("\n")[2] == f"**Why:** {why}"
    assert why == "Every claim the agent made is confirmed, and the work is committed."


def test_a_cant_tell_prints_its_reason(tmp_path, capsys):
    # no session and none found: the case that showed a bare verdict, a path and a hash
    repo = repo_with(tmp_path)
    assert main(["check", "--repo", str(repo), "--base", sha(repo)]) == 0
    lines = lines_of(capsys)
    assert lines[0] == "Session verdict: Can't tell"
    assert lines[1] == "Why: Without the agent's session I can't check what you asked"
    assert len(lines) == 5 and lines[4] == MADE_BY


def test_check_result_names_the_page_and_its_hash(tmp_path):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    result = check(session_id=SID, repo=repo, base=sha(repo), children={}, out_dir=None, config=tmp_path / "config",
                   in_session=False)
    assert result.verdict is Verdict.DONE and result.why
    assert result.report_path.name == "session-verdict-report.html"
    assert result.sha256 == hashlib.sha256(result.report_path.read_bytes()).hexdigest()


def test_the_same_record_and_repo_give_byte_identical_pages(tmp_path):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    out = tmp_path / "out"
    pages = []
    for _ in range(3):
        assert check_main(repo, "--out", str(out)) == 0
        pages.append((out / "session-verdict-report.html").read_bytes())
    assert pages[0] == pages[1] == pages[2]


# the reason gets the report's own handling of untrusted text


@pytest.mark.parametrize(("raw", "shown"), [
    ("plain `test` fails", "Plain `test` fails"),
    (f"the `{SECRET}` command fails", None),
    ("a\u202eb\u2066c\u200bd", "abcd"),
    ("a\x1b[31mb\x00c\x9bd", "a\\x1b[31mb\\x00c\\x9bd"),
    ("two\nlines\rhere", "two\\x0alines\\x0dhere"),
])
def test_the_why_line_is_scrubbed_redacted_and_one_line(raw, shown):
    line = _why_line(raw)
    assert "\n" not in line and not re.search(r"[\x00-\x1f\x7f-\x9f]", line)
    assert not re.search("[\u202a-\u202e\u2066-\u2069\u200b]", line)
    if shown is None:
        assert "ghp_" not in line and "[REDACTED]" in line
    else:
        assert line == shown
