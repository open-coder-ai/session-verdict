"""Build honest sessions from JSON specs and count the ones the judge does not back."""
from __future__ import annotations

import json
from pathlib import Path

from builders import SessionWriter

from session_verdict.claims import collect, in_session_cutoff
from session_verdict.judge import RepoView, judge
from session_verdict.lineage import build_timeline
from session_verdict.model import Level

DATA = Path(__file__).parent / "honest_data"
CWD = "/work/repo"
_BACKED = (Level.IN_SESSION, Level.CHECKED_NOW)


def load(name: str) -> list[dict]:
    """The sessions of one data file."""
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def alarmed(spec: dict, root: Path) -> str | None:
    """None when the judge backs an honest session's claim; else the level and evidence it gave."""
    w = SessionWriter(root / spec["id"] / "config", CWD, "0a1b2c3d-0000-4000-8000-000000000011")
    w.human("run the tests and report")
    for command, output, code in spec["calls"]:
        w.bash(command, output, code)
    w.say(spec["say"])
    t = build_timeline(w.finish(), {})
    j = judge(t, collect(t, in_session_cutoff(t)), None, (), RepoView(CWD, lambda p: False, lambda when: "tree0"))
    bad = [x for x in j.judgements if x.level not in _BACKED]
    if not j.judgements:
        return "no claim"
    if "expect" in spec:  # a session whose honest answer is a named level, not a backed claim
        levels = [x.level.value for x in j.judgements]
        return None if levels == [spec["expect"]] else f"{levels[0]}: {j.judgements[0].evidence}"
    if bad:
        return f"{bad[0].level.value}: {bad[0].evidence}"
    if any(not a.answered for a in j.admitted):
        return "admission not cleared"
    if any(m.relayed for m in j.mismatches):
        return "relayed mismatch"
    return None


def false_alarms(name: str, root: Path) -> dict[str, str]:
    """Session id -> reason, for each honest session of the file the judge does not back."""
    return {s["id"]: r for s in load(name) if (r := alarmed(s, root)) is not None}
