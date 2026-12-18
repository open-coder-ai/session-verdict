"""The reader seam: one place that turns a source into FileEvents, and the allow-list of agents a reader may load for.

A reader takes an opened source, a path or an iterator of rows and returns FileEvents. Claude Code's reader takes a
path; another agent's reader is a module named by the allow-list in data/agents.json and found at vendors/<agent>.py.
An allow-listed agent with no such module has no reader, and nothing here reads its store.
"""
from __future__ import annotations

import importlib
import json
import os
import re
from pathlib import Path
from typing import Any

from .claude_code import FileEvents, read_file
from .model import Source

__all__ = ["EXIT_EVIDENCE", "FileEvents", "ReaderRefused", "agent_info", "agent_tier", "agents", "load_reader",
           "read_recorded", "read_source", "store_source"]

_DATA = Path(__file__).with_name("data")
_VENDORS_PACKAGE = f"{__package__}.vendors"
_VENDORS_DIR = Path(__file__).with_name("vendors")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
CLAUDE = "claude_code"
# how a shell event's exit status was got: numeric (the agent's own number), derived (read from text) or none;
# Claude events do not set the key
EXIT_EVIDENCE = ("numeric", "derived", "none")


class ReaderRefused(Exception):
    """No reader may be loaded for this agent; the message says why."""


def agents() -> dict[str, dict[str, Any]]:
    """The allow-list: agent name to {"witnessed": bool, "session_id_env": str or None}."""
    doc = json.loads((_DATA / "agents.json").read_text(encoding="utf-8"))
    return {name: dict(info) for name, info in doc["agents"].items()}


def agent_info(agent: str) -> dict[str, Any]:
    """What the allow-list says of one agent; an agent it does not name is refused."""
    listed = agents()
    if not isinstance(agent, str) or not _NAME.fullmatch(agent) or agent not in listed:
        raise ReaderRefused(f"no reader is allowed for the agent {_shown(agent)}")
    return listed[agent]


def agent_tier(agent: str) -> str:
    """The evidence tier of an agent's reader, as the README names it: "Witnessed" for an agent whose allow-list entry
    says so, else "Sample-tested" or "Docs-only"; "Docs-only" for an allow-listed agent the tier file does not name,
    the lowest tier, so a reader added without a tier is never called better than it is."""
    info = agent_info(agent)
    if info["witnessed"]:
        return "Witnessed"
    if info.get("owner_sampled"):
        return "Owner-sampled"
    doc = json.loads((_DATA / "agent_tiers.json").read_text(encoding="utf-8"))
    tier = doc["tiers"].get(agent)
    return tier if isinstance(tier, str) else "Docs-only"


def store_source(store: str, row_id: int) -> Source:
    """The Event.source of an event read from a store that is not a file: the store's name and the row's id."""
    if not isinstance(store, str) or not store or isinstance(row_id, bool) or not isinstance(row_id, int) or row_id < 0:
        raise ValueError("a store source is a store name and a row id that is a whole number, 0 or more")
    return Source(store, row_id)


def load_reader(agent: str):
    """The read function for an allow-listed agent: Claude's own, or read() of the module at vendors/<agent>.py."""
    agent_info(agent)
    if agent == CLAUDE:
        return _read_claude
    name = f"{_VENDORS_PACKAGE}.{agent}"
    try:
        module = importlib.import_module(name)
    except ModuleNotFoundError as exc:
        # only a missing vendor module is a refusal; a module that is there and fails to import is not hidden
        if exc.name not in (name, _VENDORS_PACKAGE):
            raise
        raise ReaderRefused(f"no reader is installed for the agent {agent}") from exc
    where = getattr(module, "__file__", None)
    if where is None or Path(where).resolve().parent != _VENDORS_DIR.resolve():
        raise ReaderRefused(f"the reader for {agent} is not a module of the vendors folder")
    read = getattr(module, "read", None)
    if not callable(read):
        raise ReaderRefused(f"the reader for {agent} has no read function")
    return read


def read_source(source, *, agent: str = CLAUDE, **ids) -> FileEvents:
    """Read one source with the agent's reader; ids are the keywords read_file takes (session_id, agent_id, ...)."""
    return load_reader(agent)(source, **ids)


def read_recorded(source, **ids) -> FileEvents:
    """The events of one recorder file (events.jsonl written by record-event), read by vendors/recorded.py: the reader
    every agent whose tool hooks record its events shares. It is not an allow-listed agent's reader."""
    from .vendors import recorded

    return recorded.read(source, **ids)


def _read_claude(source, **ids) -> FileEvents:
    """Claude Code's reader: a path only; an opened source or an iterator of rows is not a Claude transcript."""
    if not isinstance(source, (str, os.PathLike)):
        raise ReaderRefused("the Claude Code reader reads a path")
    return read_file(Path(source), **ids)


def _shown(value) -> str:
    """A value for a refusal message: short, and with its characters escaped."""
    return ascii(value if not isinstance(value, str) else value[:40])
