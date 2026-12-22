"""Read one session of another agent from a file or folder the developer named, and turn it into the Timeline a check
judges.

The agent's reader is the one readers.load_reader finds at vendors/<agent>.py. The check gets the same Timeline shape a
Claude Code transcript or a recording gives, so the judging path is the one every reader feeds.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from . import records
from .lineage import _file_gaps, _merge
from .locate import LocateError, NoSession, valid_session_id
from .model import Actor, AgentInfo, Kind, Timeline
from .readers import ReaderRefused, load_reader

_MAIN = "main"


def has_reader(agent: str) -> bool:
    """Whether a reader can be loaded for the agent: it is allow-listed and has its module in vendors/."""
    try:
        load_reader(agent)
    except ReaderRefused:
        return False
    return True


def find_source(value: str, forbidden: tuple[str, ...]) -> Path | None:
    """The file or folder --session names when it is a path that exists; None when it is not one (an id).

    Never one inside a forbidden folder (the repo, where the agent could have written it) or a link that leaves its
    own folder.
    """
    if not isinstance(value, str) or "\0" in value or not os.path.lexists(os.path.expanduser(value)):
        return None
    path = Path(os.path.abspath(os.path.expanduser(value)))
    real = os.path.realpath(path)
    for root in forbidden:
        if records.inside(str(path), root) or records.inside(real, os.path.realpath(root)):
            raise NoSession(f"the session file {path} is inside the repo, where the agent could have written it")
    if os.path.islink(path) and not records.inside(real, os.path.realpath(path.parent)):
        raise NoSession(f"the session file {path} is a link that leads outside its folder")
    if not (os.path.isfile(real) or os.path.isdir(real)):
        raise LocateError(f"the session {path} is not a file or a folder")
    return path


def session_name(path: Path) -> tuple[str, str]:
    """The session id and the output folder name for a source: its own name when that is a valid id, and always a
    folder of its own, keyed by where the source is, so two sources cannot overwrite each other's report."""
    stem = path.stem if path.is_file() else path.name
    where = hashlib.sha256(os.fsencode(os.path.realpath(path))).hexdigest()[:8]
    folder = f"file-{stem}-{where}"
    return (stem if valid_session_id(stem) else folder), folder


def build(agent: str, path: Path, session_id: str) -> Timeline:
    """The Timeline of one session source: its events numbered in order, its main agent, each sub-agent a reader marked
    on its events, and the gaps the reader and the source give. A sub-agent in the same file is read, so it is linked."""
    name = path.name
    read = load_reader(agent)(os.fspath(path), session_id=session_id, agent_id=_MAIN, parent_agent_id=None,
                              actor=Actor.MAIN, source_name=name, session_dir=None, root=None)
    events, _seq_of = _merge([read.events])
    gaps = _file_gaps(read, name)
    cwd = next((e.detail["cwd"] for e in events if e.kind is Kind.SHELL and e.detail.get("cwd")), None)
    agents_seen = {_MAIN: AgentInfo(_MAIN, None, Actor.MAIN, True, True, None, "", name)}
    for e in events:
        if e.actor is Actor.SUBAGENT and e.agent_id not in agents_seen:
            agents_seen[e.agent_id] = AgentInfo(e.agent_id, e.parent_agent_id, e.actor, True, True, None, "", name)
    return Timeline(session_id, cwd, read.version, events, agents_seen, gaps, {name: read.read.sha256},
                    next((e.timestamp for e in events if e.timestamp), None), read.invisible_removed)
