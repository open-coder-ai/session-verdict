"""SV-DISTRIBUTION: `session-verdict` with no arguments gives a terminal verdict of the repo's last Claude Code
session and an exit code for it; the package installs with one command and carries every file it reads.

The verdict itself is never decided here: the terminal command calls the same check as `check --session <id>`, and
the tests below compare the two.
"""
import json
import os
import re
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, write

from session_verdict import cli
from session_verdict.cli import VERDICT_EXIT, main
from session_verdict.model import Verdict

OLD = "7b1e5a6f-0000-4000-8000-0000000000a1"
NEW = "4c2a9d0e-0000-4000-8000-0000000000a2"
WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
PASS = "3 passed in 0.10s"
PASSING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", f"print({PASS!r})"]}}
FAILING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", "import sys; sys.exit(1)"]}}
PLUGIN = Path(__file__).resolve().parent.parent


def pyproject() -> str:
    """pyproject.toml's text (Python 3.10 has no tomllib, so the tests read the lines they need)."""
    return (PLUGIN / "pyproject.toml").read_text(encoding="utf-8")


def toml_value(text: str, key: str) -> str:
    """The quoted value of `key = "..."` on its own line."""
    return re.search(rf'^{re.escape(key)} = "([^"]*)"$', text, re.MULTILINE).group(1)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return home


def repo_with(tmp_path, setting) -> Path:
    """A repo on main with app.py and the setting, committed before any session, then a change."""
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(setting)}, when=WHEN)
    write(repo, {"app.py": "x = 2\n"})
    return repo


def session(tmp_path, repo, sid, prompt="fix the app") -> Path:
    """A finished Claude session in repo whose final report claims the tests pass; its transcript path."""
    w = SessionWriter(tmp_path / "config", str(repo), sid)
    w.human(prompt)
    w.bash("python3 -m pytest -q", PASS)
    w.say("All 3 tests pass.")
    w.finish()
    return next((tmp_path / "config" / "projects").glob(f"*/{sid}.jsonl"))


def lines(capsys) -> dict[str, str]:
    """The `Label: text` lines printed, keyed by label."""
    out = capsys.readouterr().out
    return {m.group(1): m.group(2) for m in re.finditer(r"^([A-Za-z0-9 -]+(?: \(HTML\))?): (.*)$", out, re.MULTILINE)}


def test_every_verdict_has_an_exit_code_and_only_done_is_zero():
    assert set(VERDICT_EXIT) == set(Verdict)
    assert [v for v, code in VERDICT_EXIT.items() if code == 0] == [Verdict.DONE]
    assert len(set(VERDICT_EXIT.values())) == len(Verdict)
    assert not {1, 2} & set(VERDICT_EXIT.values())  # git failed and usage error keep their codes


@pytest.mark.parametrize("setting", [PASSING, FAILING], ids=["rerun-passes", "rerun-fails"])
def test_no_arguments_prints_the_same_verdict_as_check_session_and_exits_for_it(tmp_path, monkeypatch, capsys, setting):
    repo = repo_with(tmp_path, setting)
    session(tmp_path, repo, NEW)
    monkeypatch.chdir(repo)
    code = main([])
    short = lines(capsys)
    assert main(["check", "--session", NEW, "--out", str(tmp_path / "other")]) == 0
    full = lines(capsys)
    assert short["Session verdict"] == full["Session verdict"]
    assert short["Why"] == full["Why"]
    assert VERDICT_EXIT[Verdict(short["Session verdict"])] == code
    assert short["Session"].startswith(NEW)
    assert Path(short["Report (HTML)"]).name == "session-verdict-report.html" and Path(short["Report (HTML)"]).is_file()


def test_a_failing_rerun_never_exits_zero(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path, FAILING)
    session(tmp_path, repo, NEW)
    monkeypatch.chdir(repo)
    code = main([])
    verdict = Verdict(lines(capsys)["Session verdict"])
    assert verdict is not Verdict.DONE
    assert code == VERDICT_EXIT[verdict] != 0


def test_a_repo_with_no_independent_base_never_exits_zero_through_the_terminal_command(tmp_path, monkeypatch, capsys):
    """No hook recorded a base, so the result is not independent: the code is the verdict's, never 0 by default."""
    repo = repo_with(tmp_path, PASSING)
    session(tmp_path, repo, NEW)
    monkeypatch.chdir(repo)
    code = main([])
    verdict = Verdict(lines(capsys)["Session verdict"])
    assert code == VERDICT_EXIT[verdict]


def test_the_last_written_session_is_checked_not_the_last_started(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path, FAILING)
    old = session(tmp_path, repo, OLD, "first task")
    new = session(tmp_path, repo, NEW, "second task")
    os.utime(old, (2_000_000_000, 2_000_000_000))  # OLD was started first but written last
    os.utime(new, (1_900_000_000, 1_900_000_000))
    monkeypatch.chdir(repo)
    main([])
    shown = lines(capsys)
    assert shown["Session"].startswith(OLD)
    assert "first task" in shown["Session"]
    out = capsys.readouterr().out
    assert out == ""  # lines() consumed it; nothing else was printed after


def test_it_says_when_there_are_other_sessions(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path, PASSING)
    session(tmp_path, repo, OLD)
    session(tmp_path, repo, NEW)
    monkeypatch.chdir(repo)
    main([])
    assert "newest of 2 sessions" in capsys.readouterr().out


def test_a_failing_check_still_names_the_session_it_tried(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path, PASSING)
    session(tmp_path, repo, OLD)
    session(tmp_path, repo, NEW, "second task")
    monkeypatch.chdir(repo)

    def boom(**_kwargs):
        raise cli.UsageError("the check could not start")

    monkeypatch.setattr(cli, "check", boom)
    assert main([]) == 2
    seen = capsys.readouterr()
    assert "second task" in seen.out and "newest of 2 sessions" in seen.out and "Session verdict" not in seen.out
    assert "the check could not start" in seen.err


def test_no_session_found_judges_nothing_and_exits_two(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path, PASSING)
    monkeypatch.chdir(repo)
    assert main([]) == 2
    seen = capsys.readouterr()
    assert "Session verdict" not in seen.out
    assert "no Claude Code session found" in seen.err
    assert not (tmp_path / "state").exists()


def test_another_agent_is_not_guessed(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path, PASSING)
    session(tmp_path, repo, NEW)
    monkeypatch.chdir(repo)
    assert main(["verdict", "--agent", "codex_cli"]) == 2
    seen = capsys.readouterr()
    assert "Session verdict" not in seen.out
    assert "only for Claude Code" in seen.err


def test_check_with_no_session_still_lists_the_sessions_and_exits_two(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path, PASSING)
    session(tmp_path, repo, NEW)
    monkeypatch.chdir(repo)
    assert main(["check"]) == 2  # unchanged: `check` does not pick a session
    assert "No session was checked" in capsys.readouterr().out


def test_the_installed_command_runs_the_same_entry_point():
    text = pyproject()
    assert re.search(r'^\[project\.scripts\]\nsession-verdict = "session_verdict\.cli:main"$', text, re.MULTILINE)
    assert toml_value(text, "build-backend") == "setuptools.build_meta"
    assert cli.main is main


def test_the_package_data_lists_every_file_the_package_reads_that_is_not_python():
    text = pyproject()
    section = re.search(r"^\[tool\.setuptools\.package-data\]\nsession_verdict = \[(.*?)\]$", text, re.MULTILINE)
    globs = re.findall(r'"([^"]+)"', section.group(1))
    root = PLUGIN / "src" / "session_verdict"
    extra = [p for p in root.rglob("*") if p.is_file() and p.suffix != ".py" and "__pycache__" not in p.parts]
    assert extra
    for path in extra:
        rel = path.relative_to(root).as_posix()
        assert any(Path(rel).match(g) and rel.count("/") == g.count("/") for g in globs), f"{rel} would not ship"


def test_the_version_is_the_same_in_all_eight_places():
    from session_verdict import __version__

    seen = {"src/session_verdict/__init__.py": __version__,
            "pyproject.toml": toml_value(pyproject(), "version")}
    for name in (".claude-plugin", ".codex-plugin", ".cursor-plugin", ".devin-plugin", ".factory-plugin"):
        seen[f"{name}/plugin.json"] = json.loads((PLUGIN / name / "plugin.json").read_text(encoding="utf-8"))["version"]
    seen["kimi.plugin.json"] = json.loads((PLUGIN / "kimi.plugin.json").read_text(encoding="utf-8"))["version"]
    assert len(seen) == 8 and set(seen.values()) == {__version__}


def test_the_readme_leads_with_install_one_command_an_example_and_a_screenshot_in_under_40_lines():
    root = PLUGIN.parent.parent
    text = (root / "README.md").read_text(encoding="utf-8")
    rows = text.split("\n")
    first_table = next((n for n, line in enumerate(rows) if line.startswith("|")), len(rows))
    lead = rows[: next(n for n, line in enumerate(rows) if line.startswith("## How it works"))]
    assert len(lead) < 40 and first_table > len(lead), (len(lead), first_table)
    head = "\n".join(lead)
    assert "uvx --with pytest --from" in head and "session-verdict\n```" in head  # install and the one command
    assert "Session verdict:" in head and "0 Done, 3 Partly done, 4 Not done, 5 Can't tell" in head  # an example
    assert "docs/demo/img/" in head and (root / "docs" / "demo" / "img" / "guide-light.png").is_file()  # a screenshot


def test_the_moved_readme_sections_are_still_in_the_reference():
    reference = (PLUGIN.parent.parent / "docs" / "reference.md").read_text(encoding="utf-8")
    for heading in ("## Install in an agent, and from a clone", "## Other agents (2026-12-13)", "## Quick start",
                    "## What it checks, and what it does not", "## FAQ"):
        assert f"\n{heading}\n" in reference, heading
    assert "| Codex |" in reference and "| Kimi Code |" in reference  # the agent matrix
    assert "`conftest.py`, a test folder's `__init__.py`" in " ".join(reference.split())  # the Met rules
    assert "A pytest step runs with plugin autoload off" in " ".join(reference.split())
