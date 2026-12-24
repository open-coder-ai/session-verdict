"""The start of a project the session made itself: the commit its clone brought, or nothing for a new project.

Used only when the plugin's hook recorded no commit for the project, as when the session began in a folder above it.
It is read from git's own log, which the agent's shell can write, so it is never independent and no setting is read
from it. Anything that could have moved it refuses it.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .gitrepo import _git, _has_own_log, _ok, epoch
from .model import Kind, Status, Timeline
from .shell import git_words, native_path, parse, same_path

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
BY_CLONE = "where the session's own clone began"
BY_INIT = "the empty project the session began"
_SKEW = 2.0
_LOG_MAX = 16 * 1024 * 1024
_ENTRY = re.compile(r"(?P<old>[0-9a-f]{40,64}) (?P<new>[0-9a-f]{40,64}) [^\t]*?> (?P<at>\d+) [+-]\d{4}\t(?P<message>.*)")
# a clone from another machine: a local folder could have been prepared by the session
_REMOTE_CLONE = re.compile(r"clone: from (?:https?://|ssh://|git://|[\w.-]+@[\w.-]+:)")
# what rewrites or removes the log this reads
_REWRITES = re.compile(r"reflog\s+(?:expire|delete)|filter-(?:branch|repo)|update-ref|\.git/(?:logs|HEAD|refs)\b|"
                       r"\brm\b(?:(?!\brm\b)[^;&|\n])*\.git\b")


def made_by_session(top: Path, timeline: Timeline) -> tuple[str, str] | None:
    """(the commit or empty tree the session's project began from, how it is known); None when it cannot be told."""
    entries = _head_log(top)
    stamps = [e.timestamp for e in timeline.events if e.timestamp]
    if not entries or not stamps:
        return None
    try:
        first, last = epoch(stamps[0]), epoch(max(stamps))
    except (ValueError, OverflowError):
        return None
    times = [int(e.group("at")) for e in entries]
    start = entries[0]
    if times != sorted(times) or not first - _SKEW <= times[0] <= last + _SKEW or set(start.group("old")) != {"0"}:
        return None  # the log runs backwards, began before the session or after it, or lost its first entry
    commands = [str(e.detail.get("command") or "") for e in timeline.events if e.kind is Kind.SHELL]
    edited = [str(e.detail.get("path") or "") for e in timeline.events if e.kind is Kind.EDIT]
    if any(_REWRITES.search(c) for c in commands) or any(".git" in re.split(r"[/\\]", p.lower()) for p in edited):
        return None
    message, commit = start.group("message"), start.group("new")
    if _REMOTE_CLONE.match(message):
        held = _git(top, ("merge-base", "--is-ancestor", commit, "HEAD"), False).returncode == 0
        return (commit, BY_CLONE) if held else None
    if message.startswith("commit (initial)") and _ran_init(top, timeline):
        return EMPTY_TREE, BY_INIT
    return None


def _head_log(top: Path) -> list[re.Match] | None:
    """Every entry of HEAD's own reflog, oldest first; None when there is none or a line cannot be read."""
    path = _ok(top, "rev-parse", "--git-path", "logs/HEAD")
    if not path or not _has_own_log(top, "HEAD"):
        return None
    try:
        if os.lstat(Path(top, path)).st_size > _LOG_MAX:
            return None
        lines = Path(top, path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    entries = [_ENTRY.fullmatch(line) for line in lines]
    return None if None in entries else entries


def _ran_init(top: Path, timeline: Timeline) -> bool:
    """Whether a `git init` of the session, not failed, made the project at top."""
    real = os.path.realpath(top)
    for event in timeline.events:
        if event.kind is not Kind.SHELL or event.status is Status.FAILED:
            continue
        for command in parse(str(event.detail.get("command") or ""), event.detail.get("cwd") or timeline.cwd or "/"):
            words = git_words(command.argv)
            if words is None or words[0] != "init" or command.cwd is None:
                continue
            named = [w for w in words[1] if not w.startswith("-")]
            # the parser spells folders as Git Bash does; Windows has to be given its own spelling
            here = os.path.join(native_path(command.cwd), native_path(named[-1]) if named else ".")
            if same_path(os.path.realpath(here), real):
                return True
    return False
