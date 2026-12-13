"""Find another agent's recorded events file for a session, and turn it into the Timeline a check judges.

recorder.py writes the events of a session whose agent's tool hooks ran to events.jsonl in that session's state folder
(cli._out_dir). This module looks there and nowhere else, reads the file through vendors/recorded.py, and gives the
check the same Timeline shape a Claude Code transcript gives, so the judging path is the one the Claude reader feeds.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import recorder
from .lineage import _file_gaps, _merge
from .model import Actor, AgentInfo, Kind, Timeline
from .readers import read_recorded

EVENTS_NAME = recorder.EVENTS_NAME
_MAIN = "main"


def recording_for(folder: Path) -> Path | None:
    """The events file in a session's state folder when one exists (even a link or a non-file, which the reader then
    refuses and says so); None when there is none or the folder itself is a link."""
    try:
        if os.path.islink(folder) or not os.path.isdir(folder):
            return None
    except OSError:
        return None
    path = Path(folder) / EVENTS_NAME
    return path if os.path.lexists(path) else None


def agent_of(path: Path, session_id: str) -> str | None:
    """The one agent the recorded lines name; None when the file is refused, holds none, or names more than one."""
    from .vendors import recorded

    try:
        rows, _unreadable, _held = recorded._lines(recorded._bytes(os.fspath(path)), session_id)
    except recorded._Refused:
        return None
    names = {row["agent"] for _line, row in rows}
    return names.pop() if len(names) == 1 else None


def build(path: Path, session_id: str) -> Timeline:
    """The Timeline of one recorded events file: its events numbered in file order, one main agent, and the gaps the
    reader and the file itself give. Nothing here is linked to a spawn, since a hook records no spawns."""
    read = read_recorded(os.fspath(path), session_id=session_id, agent_id=_MAIN, parent_agent_id=None,
                         actor=Actor.MAIN, source_name=EVENTS_NAME, session_dir=None, root=None)
    events, _seq_of = _merge([read.events])
    gaps = _file_gaps(read, EVENTS_NAME)
    cwd = next((e.detail["cwd"] for e in events if e.kind is Kind.SHELL and e.detail.get("cwd")), None)
    agents_seen = {_MAIN: AgentInfo(_MAIN, None, Actor.MAIN, True, True, None, "", EVENTS_NAME)}
    return Timeline(session_id, cwd, None, events, agents_seen, gaps, {EVENTS_NAME: read.read.sha256},
                    next((e.timestamp for e in events if e.timestamp), None), read.invisible_removed)
