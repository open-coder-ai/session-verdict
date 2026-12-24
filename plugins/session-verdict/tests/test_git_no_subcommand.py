"""A git command with no subcommand (`git --version`) is read, and the check gives the verdict it gives without it."""
from __future__ import annotations

import pytest
from loop_case import Loop, why
from loop_sessions import ASK, EDIT, GREEN, SHOP

from session_verdict.command_writes import command_writes
from session_verdict.stale import git_effect, git_place, new_branch_here


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.mark.parametrize("command", ["git --version", "python --version && git --version", "git", "git --help",
                                     "git -C x --version"])
def test_asking_git_about_itself_leaves_the_verdict_as_it_was(tmp_path, command):
    loop = Loop(tmp_path, SHOP)
    steps = [("human", ASK), EDIT, ("sh", command, "git version 2.0.0"), GREEN]
    verdict, record = loop.verdict(steps, "All tests pass.")
    assert verdict == "Done", why(record)


@pytest.mark.parametrize("argv", [("git",), ("git", "--version"), ("git", "-C"), ("git", "-C", "x"), ("git", "-c")])
def test_no_subcommand_is_an_answer(argv):
    assert git_place(argv, "/w") is None
    assert command_writes(argv, "/w") == []
    assert git_effect(argv, "status", "/w", "/w") is None
    assert not new_branch_here(argv, "switch")
