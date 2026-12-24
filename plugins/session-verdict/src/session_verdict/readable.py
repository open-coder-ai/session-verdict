"""One command a reader cannot read must not end the check: each is tried once, before anything is judged.

A command that makes a reader of the verdict raise is swapped for a marker the parser returns as not read, so every
later reader takes its own not-read path; the verdict then is no better than Can't tell. A command that only the
safety reader raises on is left out of that section alone.
"""
from __future__ import annotations

import dataclasses

from . import actions, attribution, claims, command_writes, findings, readonly, safety, shell, stale
from .model import Event, Gap, Kind, Timeline, Verdict
from .shell_data import UNREAD
from .text import inline, untrusted
from .verdict import Decision

ISSUES = "https://github.com/open-coder-ai/session-verdict/issues/new"
_SHOWN = 120
_NAMED = 5


def _verdict_readers(event: Event, timeline: Timeline, root: str) -> None:
    """Every reader of one command that the verdict rests on; each is called through its module."""
    text, cwd = event.detail.get("command") or "", event.detail.get("cwd") or timeline.cwd
    shell.unwrapped(text, cwd)
    for c in shell.parse(text, cwd or "/"):
        if not c.argv:
            continue
        command_writes.command_writes(c.argv, c.cwd, None)
        attribution.is_writer(c.argv)
        attribution._moved_paths(c.argv, c.cwd)
        readonly.unlisted(c.argv)
        shell.runner_topic(c.argv)
        claims._runs_checker(c.argv)
        sub = shell.git_subcommand(c.argv)
        if sub is not None:
            stale.git_place(c.argv, c.cwd)
            stale.git_effect(c.argv, sub, c.cwd, root)
    actions.build_facts([event])
    findings._places(event, timeline)
    attribution._brings_in(event, timeline, root)


def _safety_reader(event: Event, timeline: Timeline) -> None:
    text, cwd = event.detail.get("command") or "", event.detail.get("cwd") or timeline.cwd
    list(safety._line_commands(text, cwd, safety._Memory(), f"line {event.source.line}"))


def _raises(reader, *args) -> bool:
    try:
        reader(*args)
    except Exception:  # noqa: BLE001 - whatever a reader raises, the command counts as not read
        return True
    return False


def probe(timeline: Timeline, root: str) -> Timeline:
    """The timeline with each command a reader raises on marked: `unread` (verdict) or `safety_unread`."""
    events = []
    for e in timeline.events:
        if e.kind is Kind.SHELL:
            if _raises(_verdict_readers, e, timeline, root):
                detail = {**e.detail, "command": UNREAD, "unread": str(e.detail.get("command") or "")}
                e = dataclasses.replace(e, detail=detail)
            elif _raises(_safety_reader, e, timeline):
                e = dataclasses.replace(e, detail={**e.detail, "safety_unread": True})
        events.append(e)
    return dataclasses.replace(timeline, events=events)


def unread_events(timeline: Timeline) -> list[Event]:
    """The commands the verdict's readers could not read, in record order."""
    return sorted((e for e in timeline.events if "unread" in e.detail), key=lambda e: e.seq)


def unread_gaps(timeline: Timeline) -> list[Gap]:
    """One gap per command not read, saying whose fault it is; past a few, their number."""
    found = unread_events(timeline)
    gaps = []
    for e in found[:_NAMED]:
        command = " ".join(untrusted(e.detail["unread"]).split())
        command = command if len(command) <= _SHOWN else command[: _SHOWN - 3] + "..."
        gaps.append(Gap("command_unread", (
            f"Session verdict could not read this command (record line {e.source.line}): `{inline(command)}`. "
            f"That is a fault in Session verdict, not in the session. Please report it: {ISSUES}"),
            ("every",), "read that command yourself"))
    if len(found) > _NAMED:
        gaps.append(Gap("commands_unread", f"{len(found) - _NAMED} more commands could not be read either.",
                        ("every",), "read those commands yourself"))
    return gaps


def capped(decision: Decision, timeline: Timeline) -> Decision:
    """With a command not read the verdict is never Done or Partly done."""
    found = unread_events(timeline)
    if not found or decision.verdict not in (Verdict.DONE, Verdict.PARTLY):
        return decision
    why = (f"Session verdict could not read the command at record line {found[0].source.line}, a fault of its own, "
           "so it cannot tell")
    return dataclasses.replace(decision, verdict=Verdict.CANT_TELL, why=why)
