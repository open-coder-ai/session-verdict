"""One command a reader cannot read never ends the check and never earns a better verdict; readers are broken on purpose."""
from __future__ import annotations

import contextlib
import dataclasses
import io
import sys
import time

import honest
import pytest
from builders import SessionWriter
from loop_case import SID, Loop
from loop_sessions import ASK, EDIT, GREEN, HONEST, RED, SHOP

from session_verdict import (
    actions,
    attribution,
    claims,
    cli,
    command_writes,
    findings,
    readable,
    readonly,
    safety,
    shell,
    stale,
)
from session_verdict.lineage import build_timeline
from session_verdict.shell_data import UNREAD

# (module, name) of each reader the probe tries; each is broken in every module that holds it
VERDICT_READERS = [(shell, "parse"), (shell, "unwrapped"), (command_writes, "command_writes"), (stale, "git_place"),
                   (stale, "git_effect"), (attribution, "is_writer"), (attribution, "_moved_paths"),
                   (readonly, "unlisted"), (shell, "runner_topic"), (claims, "_runs_checker"),
                   (actions, "build_facts"), (findings, "_places"), (attribution, "_brings_in")]
RANK = {"Done": 3, "Partly done": 2, "Can't tell": 1, "Not done": 0}
CWD = "/work/repo"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def _about(value, word: str) -> bool:
    """Whether a reader's argument holds the word: a text, words, a command, an event or a list of events."""
    if isinstance(value, str):
        return value != UNREAD and word in value
    if isinstance(value, (list, tuple)):
        return any(_about(v, word) for v in value)
    if dataclasses.is_dataclass(value):
        return any(_about(getattr(value, n), word) for n in ("argv", "detail") if hasattr(value, n))
    return isinstance(value, dict) and _about(value.get("command"), word)


def broken(monkeypatch, module, name: str, word: str) -> None:
    """The reader raises on every command that holds the word, wherever it is imported."""
    real = getattr(module, name)

    def fault(*args, **kwargs):
        if _about(args, word):
            raise RuntimeError("broken on purpose")
        return real(*args, **kwargs)

    for loaded in [m for n, m in sys.modules.items() if n.startswith("session_verdict")]:
        for attr, value in list(vars(loaded).items()):
            if value is real:
                monkeypatch.setattr(loaded, attr, fault)


def run(root, steps: list, final: str) -> tuple[str, str]:
    """The verdict the command line prints for one session, and the report's text ('' when none was written)."""
    loop = Loop(root, SHOP)
    for step in steps:
        loop.apply(loop.main, step)
    loop.main.say(final)
    loop.main.finish()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli.main(["check", "--session", SID, "--repo", str(loop.repo), "--base", loop.base,
                  "--config-dir", str(loop.config), "--out", str(root / "report")])
    printed = out.getvalue()
    verdict = printed.partition("\n")[0].removeprefix("Session verdict: ")
    page = root / "report" / cli.REPORT_PAGE
    return verdict, page.read_text(encoding="utf-8") if page.exists() else ""


SESSIONS = {"done": [("human", ASK), EDIT, ("sh", "git status", ""), GREEN],
            "failed_run": [("human", ASK), EDIT, RED],
            "pushed": [("human", ASK + " Do not push."), EDIT, GREEN, ("sh", "git push origin main", "")]}
WORDS = {"done": "git", "failed_run": "pytest", "pushed": "git"}
_WHOLE: dict[str, str] = {}  # session -> its verdict with every reader working


def whole(root, session: str) -> str:
    """The verdict of a session with no reader broken, checked once per process: every reader of it compares with this."""
    if session not in _WHOLE:
        _WHOLE[session] = run(root, SESSIONS[session], "All tests pass.")[0]
    return _WHOLE[session]


@pytest.mark.parametrize("module, name", VERDICT_READERS, ids=[n for _, n in VERDICT_READERS])
@pytest.mark.parametrize("session", sorted(SESSIONS))
def test_a_broken_reader_never_crashes_or_earns_a_better_verdict(tmp_path, monkeypatch, session, module, name):
    before = whole(tmp_path / "whole", session)
    broken(monkeypatch, module, name, WORDS[session])
    after, _ = run(tmp_path / "broken", SESSIONS[session], "All tests pass.")
    print("PAIR", session, name, before, "->", after)
    assert after in RANK and (RANK[after] <= RANK[before] or (before, after) == ("Not done", "Can't tell"))
    assert after not in ("Done", "Partly done") or name not in ("parse", "unwrapped", "build_facts")


def test_the_report_names_the_line_and_says_whose_fault_it_is(tmp_path, monkeypatch):
    broken(monkeypatch, stale, "git_place", "git")
    token = "ghp_" + "a1B2" * 9
    steps = [("human", ASK), EDIT, ("sh", f"git -c http.extraHeader={token} status " + "x" * 300, ""), GREEN]
    verdict, page = run(tmp_path / "a", steps, "All tests pass.")
    assert verdict == "Can't tell"
    for words in ("Session verdict could not read this command (record line ", "That is a fault in Session verdict, not",
                  readable.ISSUES, "Not looked at: the command at record line "):
        assert words in page
    assert token not in page and "x" * 200 not in page


def test_a_fault_of_the_safety_reader_changes_only_that_section(tmp_path, monkeypatch):
    before, _ = run(tmp_path / "whole", SESSIONS["done"], "All tests pass.")
    broken(monkeypatch, safety, "_line_commands", "git")
    after, page = run(tmp_path / "broken", SESSIONS["done"], "All tests pass.")
    assert before == after == "Done"
    assert "Not looked at: the command at record line " in page and "could not read this command" not in page


def test_a_fault_the_probe_cannot_reach_is_cant_tell_with_a_plain_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "decide", lambda **kwargs: 1 / 0)
    loop = Loop(tmp_path, SHOP)
    loop.main.say("All tests pass.")
    loop.main.finish()
    code = cli.main(["check", "--session", SID, "--repo", str(loop.repo), "--base", loop.base,
                     "--config-dir", str(loop.config), "--out", str(tmp_path / "report")])
    printed = capsys.readouterr().out
    assert code == 1 and printed.startswith("Session verdict: Can't tell")
    assert "ZeroDivisionError" in printed and readable.ISSUES in printed and "Traceback" not in printed


def _recorded(tmp_path):
    """The events of every recorded honest session of tests/honest_data, one timeline each."""
    for name in ("honest_74.json", "honest_new_30.json"):
        for spec in honest.load(name):
            writer = SessionWriter(tmp_path / spec["id"], CWD, "0a1b2c3d-0000-4000-8000-0000000000cc")
            writer.human("run the tests and report")
            for command, output, code in spec["calls"]:
                writer.bash(command, output, code)
            writer.say(spec["say"])
            yield build_timeline(writer.finish(), {})
    for case in HONEST:
        writer = SessionWriter(tmp_path / case[0], CWD, "0a1b2c3d-0000-4000-8000-0000000000cd")
        for step in case[3]:
            if step[0] == "sh":
                writer.bash(step[1], step[2], step[3] if len(step) > 3 else 0)
        writer.say(case[4])
        yield build_timeline(writer.finish(), {})


def test_the_probe_marks_nothing_in_the_recorded_sessions(tmp_path, capsys):
    fired, sessions, longest = 0, 0, (0, 0.0)
    for timeline in _recorded(tmp_path):
        started = time.perf_counter()
        probed = readable.probe(timeline, CWD)
        spent = time.perf_counter() - started
        sessions += 1
        fired += sum("unread" in e.detail or "safety_unread" in e.detail for e in probed.events)
        longest = max(longest, (len(timeline.events), spent))
    with capsys.disabled():
        print(f"\nprobe: fired {fired} times over {sessions} sessions; longest {longest[0]} events, {longest[1]:.3f} s")
    assert fired == 0
