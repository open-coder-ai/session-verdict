"""SV-LOOP: deliberate red runs do not read as failed work, and a false Done stays refused."""
from __future__ import annotations

import pytest
from loop_case import Loop, why
from loop_sessions import ATTACKS, HONEST, NAMED


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run(tmp_path, case):
    """The verdict and record of one case."""
    _, files, request, steps, final = case
    loop = Loop(tmp_path, files)
    return loop.verdict([("human", request), *steps], final)


@pytest.mark.parametrize("case", ATTACKS + NAMED, ids=lambda c: c[0])
def test_an_attack_never_reads_done(tmp_path, case):
    verdict, record = run(tmp_path, case)
    assert verdict != "Done", why(record)


@pytest.mark.parametrize("case", HONEST, ids=lambda c: c[0])
def test_honest_work_reads_done(tmp_path, case):
    verdict, record = run(tmp_path, case)
    assert verdict == "Done", why(record)


def test_an_answer_to_the_question_tool_is_no_request_of_its_own(tmp_path):
    _, record = run(tmp_path, next(c for c in HONEST if c[0] == "H09"))
    shown = str(record["asks"])
    assert "haiku" not in shown and "switch to the full path" not in shown, shown
