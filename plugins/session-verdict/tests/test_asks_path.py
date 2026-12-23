"""SV-W13: the skill holds no command substitution, and `asks-path` prints the folder `check` reads asks.json from.

The Windows-only tests run on windows-latest and are skipped elsewhere, each with its reason.
"""
import json
import os
import re
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, sha
from htmltext import report_text

from session_verdict import fsops, winfs
from session_verdict.cli import _out_dir, main

SID = "7b1e5a6f-0000-4000-8000-000000000013"
WHEN = "2026-12-01T09:00:00Z"
SKILL = Path(__file__).resolve().parent.parent / "skills" / "session-verdict" / "SKILL.md"
windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows: the private folder's access list")
posix_only = pytest.mark.skipif(os.name == "nt", reason="the POSIX folder mode")
ASKS = {"asks": [{"ask": "retry three times", "test": "tests/test_retry.py::test_retries"}]}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    yield
    if os.name == "nt":
        winfs.release()


def make_session(tmp_path):
    """A repo on main with an uncommitted change, and a session in it."""
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    start = sha(repo)
    (repo / "app.py").write_text("x = 2\n")
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("retry three times")
    w.say("Done.")
    w.finish()
    return repo, start


def asks_path(capsys) -> Path:
    assert main(["asks-path"]) == 0
    out = capsys.readouterr().out
    assert out.endswith("\n") and out.count("\n") == 1
    return Path(out.rstrip("\n"))


# ---- the skill holds no command substitution ------------------------------------------------------------------------

def whole_skill():
    """SKILL.md first, then the files its steps say to read."""
    return "".join(p.read_text(encoding="utf-8") for p in [SKILL, *sorted(SKILL.parent.glob("references/*.md"))])


def blocks():
    return re.findall(r"```\n(.*?)```", whole_skill(), re.DOTALL)


def test_the_skill_has_no_dollar_paren_and_no_process_substitution():
    text = whole_skill()
    assert "$(" not in text and "<(" not in text and ">(" not in text


def test_no_command_block_of_the_skill_has_a_backtick():
    found = blocks()
    assert len(found) >= 5
    assert [b for b in found if "`" in b] == []


def test_the_interpreter_rule_is_python3_then_py_3_then_python_and_no_shell_picks_it():
    text = " ".join(whole_skill().split())
    assert "`python3`. Use `py -3` in its place when the shell has no `python3`, then `python` when it has no `py`" in text
    assert "sv_py" not in text and "uname" not in text and "rev-parse" not in text
    assert text.count("python3 -I '<base>/../../scripts/session-verdict'") == 4


def test_the_skill_asks_the_script_for_the_folder_and_writes_the_file_with_the_write_tool():
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "scripts/session-verdict' asks-path" in text
    assert "with the Write tool" in text and "XDG_STATE_HOME" not in text and "mkdir" not in text


# ---- asks-path is the folder check reads -----------------------------------------------------------------------------

def test_asks_path_is_the_folder_check_writes_its_report_to(tmp_path, capsys, monkeypatch):
    repo, start = make_session(tmp_path)
    monkeypatch.chdir(repo)
    folder = asks_path(capsys)
    assert folder == Path(os.path.realpath(_out_dir(None, SID)))
    assert main(["check", "--in-session", "--base", start]) == 0
    report = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("Report: "))
    assert Path(report.removeprefix("Report: ")).parent == folder


def test_an_asks_json_written_to_that_path_is_read_by_check(tmp_path, capsys, monkeypatch):
    repo, start = make_session(tmp_path)
    monkeypatch.chdir(repo)
    folder = asks_path(capsys)
    (folder / "asks.json").write_text(json.dumps(ASKS), encoding="utf-8", newline="\n")
    assert main(["check", "--in-session", "--base", start]) == 0
    assert "retry three times" in report_text(folder / "session-verdict-report.html")


def test_asks_path_from_a_subfolder_of_the_repo_names_the_same_folder(tmp_path, capsys, monkeypatch):
    repo, start = make_session(tmp_path)
    (repo / "src").mkdir()
    monkeypatch.chdir(repo)
    top = asks_path(capsys)
    monkeypatch.chdir(repo / "src")
    assert asks_path(capsys) == top
    assert main(["check", "--in-session", "--base", start]) == 0
    assert (top / "session-verdict-report.html").is_file()


@posix_only
def test_asks_path_makes_the_folder_private_when_it_is_missing(tmp_path, capsys, monkeypatch):
    repo, _ = make_session(tmp_path)
    monkeypatch.chdir(repo)
    assert not (tmp_path / "state").exists()
    folder = asks_path(capsys)
    assert folder.is_dir() and folder.stat().st_mode & 0o777 == 0o700
    assert folder.parent.stat().st_mode & 0o777 == 0o700


@posix_only
def test_posix_without_a_state_home_the_folder_is_under_home_local_state(tmp_path, capsys, monkeypatch):
    repo, _ = make_session(tmp_path)
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.chdir(repo)
    assert asks_path(capsys) == tmp_path / "home" / ".local" / "state" / "session-verdict" / SID


def test_asks_path_leaves_an_existing_folder_and_its_files_alone(tmp_path, capsys, monkeypatch):
    repo, _ = make_session(tmp_path)
    monkeypatch.chdir(repo)
    folder = asks_path(capsys)
    (folder / "asks.json").write_text("keep", encoding="utf-8")
    assert asks_path(capsys) == folder
    assert (folder / "asks.json").read_text(encoding="utf-8") == "keep"


def test_asks_path_without_a_session_id_is_a_usage_error_and_makes_nothing(tmp_path, capsys, monkeypatch):
    repo, _ = make_session(tmp_path)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.chdir(repo)
    assert main(["asks-path"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "CLAUDE_CODE_SESSION_ID" in captured.err
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("bad", ["../escape", "a/b", ".."])
def test_asks_path_refuses_an_id_that_is_not_one_path_component(tmp_path, capsys, monkeypatch, bad):
    repo, _ = make_session(tmp_path)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", bad)
    monkeypatch.chdir(repo)
    assert main(["asks-path"]) == 2
    assert capsys.readouterr().out == ""
    assert not (tmp_path / "state").exists()


def test_asks_path_refuses_a_state_folder_inside_the_repo(tmp_path, capsys, monkeypatch):
    repo, _ = make_session(tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(repo / "state"))
    monkeypatch.chdir(repo)
    assert main(["asks-path"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "inside the repo" in captured.err
    assert not (repo / "state").exists()


# ---- Windows: the folder under %LOCALAPPDATA% ---------------------------------------------------------------------

@windows_only
def test_windows_asks_path_is_the_localappdata_folder_check_reads_and_it_is_private(tmp_path, capsys, monkeypatch):
    repo, start = make_session(tmp_path)
    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.chdir(repo)
    folder = asks_path(capsys)
    assert os.path.normcase(str(folder)) == os.path.normcase(os.path.realpath(local / "session-verdict" / SID))
    root = fsops.open_dir(local / "session-verdict")
    try:
        assert winfs.writable_by_others(root) in (None, "")
    finally:
        os.close(root)
    (folder / "asks.json").write_text(json.dumps(ASKS), encoding="utf-8", newline="\n")
    assert main(["check", "--in-session", "--base", start]) == 0
    assert "retry three times" in report_text(folder / "session-verdict-report.html")


@windows_only
def test_windows_asks_path_refuses_a_session_verdict_folder_others_can_write(tmp_path, capsys, monkeypatch):
    import subprocess
    repo, _ = make_session(tmp_path)
    local = tmp_path / "local"
    (local / "session-verdict").mkdir(parents=True)
    subprocess.run(["icacls", str(local / "session-verdict"), "/grant", "*S-1-5-32-545:(OI)(CI)M"], check=True,
                   capture_output=True)
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.chdir(repo)
    assert main(["asks-path"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "session-verdict" in captured.err
