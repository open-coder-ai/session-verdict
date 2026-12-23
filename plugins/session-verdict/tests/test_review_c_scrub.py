"""Review group C item 10: file names and paths are scrubbed in the report and the record."""

import pytest
from builders import SessionWriter
from gitfix import write
from htmltext import report_text
from review_c import (
    SID,
    check_main,
    done_session,
    repo_with,
    state,
)

from session_verdict.export import _clean


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return home



# item 10: scrubbed paths and file names

BIDI = "\u202e"
ZERO = "\u200b"


def test_plain_and_paths_scrub_invisible_characters():
    from session_verdict import verdict

    assert verdict._plain(f"a{BIDI}b{ZERO}c.py") == "abc.py"
    assert verdict._paths([f"x{BIDI}y.py"]) == "`xy.py`"
    assert BIDI not in verdict._code(f"d{BIDI}ir/file.py")


def test_record_json_strings_are_scrubbed():
    cleaned = _clean({f"k{BIDI}ey": f"p{BIDI}a{ZERO}th"})
    assert cleaned == {"key": "path"}


def test_a_file_name_with_invisible_characters_is_clean_in_report_and_record(tmp_path):
    name = f"ev{BIDI}il{ZERO}.py"
    repo = repo_with(tmp_path, files={name: "a = 1\n"})
    done_session(tmp_path, repo)
    write(repo, {name: "a = 2\n"})
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    record = state(tmp_path).joinpath("record.json").read_text(encoding="utf-8")
    assert "evil.py" in report
    for text in (report, record):
        assert BIDI not in text and ZERO not in text and "\\u202e" not in text and "\\u200b" not in text


def test_a_cwd_and_edit_path_with_invisible_characters_is_clean_in_the_record(tmp_path):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.edit(f"{repo}/a{BIDI}b{ZERO}.py", "x", "y")
    w.say("Done.")
    w.finish()
    assert check_main(repo) == 0
    record = state(tmp_path).joinpath("record.json").read_text(encoding="utf-8")
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    for text in (report, record):
        assert BIDI not in text and ZERO not in text and "\\u202e" not in text and "\\u200b" not in text


