"""Every program name in the data files, alone and cut short, goes through each reader of a command: none may raise."""
from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

from builders import SessionWriter

from session_verdict import actions, attribution, findings, prohibitions, safety
from session_verdict.claims import collect, in_session_cutoff
from session_verdict.judge import RepoView, judge
from session_verdict.lineage import build_timeline
from session_verdict.model import Kind

DATA = Path(__file__).resolve().parent.parent / "src" / "session_verdict" / "data"
CWD = "/work/repo"
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{0,30}$")
# alone, asked about itself, an empty argument, a lone dash, and options cut off before their value
FORMS = ("", " --version", " --help", " -h", " ''", " -", " -C", " -c", " --prefix", " -R")


def _names() -> list[str]:
    """Each key, and each first word of a string, of every data file that is shaped like a program name."""
    found: set[str] = set()

    def walk(value) -> None:
        if isinstance(value, dict):
            found.update(k for k in value if NAME.match(k))
            for inner in value.values():
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)
        elif isinstance(value, str) and NAME.match(word := value.split(" ")[0]):
            found.add(word)

    for path in sorted(DATA.glob("*.json")):
        walk(json.loads(path.read_text(encoding="utf-8")))
    return sorted(found)


def _read(timeline, event) -> None:
    """Every reader of one command, called without the guard some of them have around a whole session."""
    events = timeline.events
    final = [events[-1]]
    ledger = actions._ledger(events, final, [], [])
    assert not safety.build(events, ledger.facts, "All tests pass.", cwd=CWD).failed
    claims = collect(timeline, in_session_cutoff(timeline))
    judge(timeline, claims, None, (), RepoView(CWD, lambda path: False, lambda when: "tree"))
    prohibitions._build(events, ledger, CWD)
    attribution._evidence(timeline, CWD)
    attribution._brings_in(event, timeline, CWD)
    attribution._script_named({"app.py"}, timeline)
    attribution._opaque_times(timeline)
    attribution._forging(timeline)
    attribution._commits(event, timeline, 0)
    findings._places(event, timeline)
    findings.unparsed_shell_gaps(timeline)
    findings.wrapper_gaps(timeline, [], Path(CWD))


def test_no_reader_raises_on_a_program_name_alone_or_cut_short(tmp_path):
    names = _names()
    assert {"git", "npm", "gh", "python", "curl"} <= set(names)
    writer = SessionWriter(tmp_path / "config", CWD, "0a1b2c3d-0000-4000-8000-0000000000bb")
    writer.human("Run the tests. Do not push.")
    writer.bash("python -m pytest -q", "1 passed in 0.01s", 0)
    for name in names:
        for form in FORMS:
            writer.bash(name + form, "", 0)
    writer.say("All tests pass. I pushed the branch.")
    timeline = build_timeline(writer.finish(), {})
    shell = [e for e in timeline.events if e.kind is Kind.SHELL]
    around = [e for e in timeline.events if e.kind is not Kind.SHELL]
    raised: dict[str, str] = {}
    for event in shell[1:]:
        one = sorted([*around, shell[0], event], key=lambda e: e.seq)
        try:
            _read(dataclasses.replace(timeline, events=one), event)
        except Exception as exc:  # noqa: BLE001 - every failing command is named, not only the first
            raised[event.detail["command"]] = f"{type(exc).__name__}: {exc}"[:200]
    assert raised == {}
