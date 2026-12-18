"""A base recovered from git history, for a session whose hook recorded none.

The order is fixed: the branch's own reflog entry at the session's first timestamp, else the newest commit older than
that start, else the parent of the first commit the session made. Whatever is found is a guess made from files the agent
could have changed, so it is never independent (only a typed `--base <sha>` is), and it is refused, never used, when
anything on the record contradicts it:

- it is not in HEAD's history (the history was rewritten);
- it is dated after the session started (clock skew between the transcript and the commits);
- it already holds text the session's own edits wrote (the base is later than the work it should predate);
- the session ran `git commit` successfully, yet no commit lies after the base.

A refused recovery leaves today's behaviour (no base from the hook) and says why.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .gitrepo import _commit, _git, _has_own_log, _ok, _reflog, epoch, show_file
from .model import Kind, Status, Timeline

SKEW = 2.0  # seconds a commit date may exceed the session start before the two clocks are called inconsistent
_WALK = 5000  # first-parent commits looked at
_MIN_NEW = 8  # an edit's new text shorter than this proves nothing about the base
_COMMITS = re.compile(r"\bgit\b(?:\s+-\S+(?:\s+\S+)?)*\s+commit\b")

BY_REFLOG = "the branch's reflog entry at the session's first timestamp"
BY_DATE = "the newest commit older than the session's first timestamp"
BY_FIRST = "the parent of the first commit the session made"


@dataclass(frozen=True)
class Recovered:
    commit: str | None
    how: str | None
    reason: str | None  # why nothing was recovered or why the recovered commit was refused


def recover(top: Path, timeline: Timeline, started: str | None = None) -> Recovered:
    """The recovered base commit and the rule that found it, or the reason there is none. `started` is a start time the
    reader could not put on the timeline (Cursor's, to the minute): used only when the timeline has none."""
    stamp = timeline.first_timestamp or started
    if stamp is None:
        return Recovered(None, None, "the session has no start time to look the repo up at")
    try:
        start = epoch(stamp)
    except (ValueError, OverflowError):
        return Recovered(None, None, "the session's start time could not be read")
    head = _commit(top, "HEAD")
    if head is None:
        return Recovered(None, None, "the repo has no commits")
    refused: list[str] = []
    for how, found in ((BY_REFLOG, _by_reflog(top, start)), (BY_DATE, _by_date(top, start)),
                       (BY_FIRST, _by_first_commit(top, timeline, start))):
        if found is None:
            continue
        why = contradicted(top, found, head, start, timeline)
        if why is None:
            return Recovered(found, how, None)
        refused.append(f"{how} gave {found[:12]}, which {why}")
    return Recovered(None, None, "; ".join(refused) or "git history holds no commit before the session")


def _by_reflog(top: Path, start: float) -> str | None:
    """The branch tip the branch's own reflog gives at start: its newest entry at or before it. None when HEAD is on
    no branch, the branch has no reflog of its own, the entry is not clearly before the start (another entry in the
    same second), or the log's times run backwards (an entry written with a clock set earlier)."""
    branch = _ok(top, "symbolic-ref", "-q", "--short", "HEAD")
    ref = f"refs/heads/{branch}" if branch else None
    if ref is None or not _has_own_log(top, ref):
        return None
    entries = _reflog(top, ref)  # newest first
    times = [at for _, at in entries]
    if not entries or times != sorted(times, reverse=True):
        return None
    if any(int(at) == int(start) for at in times):
        return None
    return next((commit for commit, at in entries if at < start), None)


def _first_parent(top: Path) -> list[tuple[str, float]]:
    """HEAD's first-parent commits, newest first, as (commit, committer time)."""
    out = _ok(top, "rev-list", "--first-parent", f"--max-count={_WALK}", "--format=%H %ct", "HEAD", "--")
    rows = []
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit() and parts[0] != "commit":
            rows.append((parts[0], float(parts[1])))
    return rows


def _by_date(top: Path, start: float) -> str | None:
    """The newest commit on HEAD's first-parent chain whose committer date is before the session's start."""
    return next((c for c, at in _first_parent(top) if at < start), None)


def _by_first_commit(top: Path, timeline: Timeline, start: float) -> str | None:
    """The parent of the oldest of the top commits of HEAD's first-parent chain, as many as `git commit` calls the
    session ended well. Dates are not used, so it works when the commit clock and the transcript's disagree; the checks
    in `contradicted` still apply. None when the session ran none, or HEAD's chain is shorter."""
    made = sum(1 for e in timeline.events if _commit_call(e))
    chain = _first_parent(top)
    if made == 0 or len(chain) < made:
        return None
    return _commit(top, f"{chain[made - 1][0]}^")


def contradicted(top: Path, commit: str, head: str, start: float, timeline: Timeline) -> str | None:
    """Why the evidence contradicts commit as the session's starting point, or None when nothing does."""
    if _git(top, ("merge-base", "--is-ancestor", commit, head), False).returncode != 0:
        return "is not in HEAD's history (the history was rewritten after the session)"
    when = _ok(top, "show", "-s", "--format=%ct", commit)
    if not (when and when.isdigit()):
        return "has no readable date"
    if int(when) > start + SKEW:
        return "is dated after the session started (the commit and transcript clocks disagree)"
    seen = _already_has(top, commit, timeline)
    if seen is not None:
        return f"already holds text the session's own edit wrote to {seen}, so it is later than the work it should precede"
    if commit == head and _committed(timeline):
        return "is HEAD itself although the session ran `git commit`, so the session's commit is not after it"
    return None


def _already_has(top: Path, commit: str, timeline: Timeline) -> str | None:
    """The first path whose content at commit already holds the new text an edit of the session wrote there."""
    root = os.path.realpath(top)
    for event in timeline.events:
        if event.kind is not Kind.EDIT or event.status is not Status.COMPLETED:
            continue
        path, new, old = event.detail.get("path"), event.detail.get("new"), event.detail.get("old") or ""
        if not (isinstance(path, str) and isinstance(new, str)) or len(new.strip()) < _MIN_NEW or new.strip() in old:
            continue
        rel = _inside(path, root)
        if rel is None:
            continue
        data = show_file(top, commit, rel)
        if data is not None and new.encode("utf-8", errors="replace") in data:
            return rel
    return None


def _inside(path: str, root: str) -> str | None:
    """path relative to the repo's top, in git's own spelling; None when it is outside or not absolute."""
    if "\0" in path or not os.path.isabs(path):
        return None
    full = os.path.normpath(path)
    try:
        rel = os.path.relpath(full, root)
    except ValueError:
        return None
    return None if rel.startswith("..") else rel.replace(os.sep, "/")


def _committed(timeline: Timeline) -> bool:
    """Whether the session ran a `git commit` that ended well."""
    return any(_commit_call(e) for e in timeline.events)


def _commit_call(event) -> bool:
    """Whether an event is a shell call of `git commit` that ended well."""
    return (event.kind is Kind.SHELL and event.status is Status.COMPLETED
            and _COMMITS.search(str(event.detail.get("command"))) is not None)
