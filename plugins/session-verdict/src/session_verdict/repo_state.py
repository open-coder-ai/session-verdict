"""What a repo held at one moment: its HEAD and every uncommitted file, so a check can tell whether the repo changed
while it ran. Read-only: only git reads, and files are read with a byte budget."""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from .gitrepo import GitError, git
from .text import inline, untrusted

# the files read for their content and the bytes read in all; past either, a file counts by its size and mtime only
MAX_FILES = 2000
MAX_BYTES = 32 * 1024 * 1024
_SHOWN = 5
# the field before the path in each kind of `git status --porcelain=v2 -z` entry
_PATH_AT = {"1": 8, "2": 9, "u": 10, "?": 1}


@dataclass(frozen=True)
class Stamp:
    """HEAD, and a digest of each file git shows as changed or untracked."""

    head: str
    files: tuple[tuple[str, str], ...]

    def moved(self, other: Stamp) -> list[str]:
        """What differs from other: `HEAD` and the paths whose state is not the same, in order."""
        found = ["HEAD"] if self.head != other.head else []
        mine, theirs = dict(self.files), dict(other.files)
        found += sorted(p for p in mine.keys() | theirs.keys() if mine.get(p) != theirs.get(p))
        return found


def _paths(status: str) -> list[str]:
    """The paths in the output of `git status --porcelain=v2 -z`, each once, in order."""
    found: list[str] = []
    for entry in status.split("\0"):
        kind = entry[:1]
        at = _PATH_AT.get(kind)
        if at is None or entry[1:2] != " ":
            continue
        path = entry.split(" ", at)[at] if kind != "?" else entry[2:]
        if path and path not in found:
            found.append(path)
    return found


def _digest(top: Path, rel: str, budget: list[int]) -> str:
    """One file's state: its content when the budget allows, else its size and mtime; a missing file says so."""
    path = os.path.join(top, rel)
    try:
        info = os.lstat(path)
    except OSError:
        return "missing"
    if os.path.islink(path):
        try:
            return "link:" + os.readlink(path)
        except OSError:
            return "link"
    if not os.path.isfile(path):
        return f"other:{info.st_mtime_ns}"
    if budget[0] <= 0 or budget[1] < info.st_size:
        return f"stat:{info.st_size}:{info.st_mtime_ns}"
    budget[0] -= 1
    budget[1] -= info.st_size
    try:
        with open(path, "rb") as handle:
            return "sha256:" + hashlib.sha256(handle.read(info.st_size + 1)).hexdigest()
    except OSError:
        return "unreadable"


def stamp(top: Path) -> Stamp | None:
    """The repo's state now; None when git could not be read (that has its own gap)."""
    try:
        head = git(top, "rev-parse", "--verify", "-q", "HEAD", check=False).strip()
        status = git(top, "status", "--porcelain=v2", "-z", "--untracked-files=all")
    except GitError:
        return None
    budget = [MAX_FILES, MAX_BYTES]
    return Stamp(head, tuple((rel, _digest(top, rel, budget)) for rel in _paths(status)))


def changed_gap_text(before: Stamp, after: Stamp) -> str:
    """The sentence for a repo whose state at the end of the check is not its state at the start."""
    moved = before.moved(after)
    shown = ", ".join(f"`{inline(untrusted(name))}`" for name in moved[:_SHOWN]) + (f" and {len(moved) - _SHOWN} more"
                                                                if len(moved) > _SHOWN else "")
    return f"The repo changed while the check ran ({shown} moved), so what the check read is not one state of it."
