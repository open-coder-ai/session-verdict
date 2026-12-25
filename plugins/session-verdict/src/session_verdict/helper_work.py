"""Work a helper agent did in a work tree of its own (`git worktree`) that the checked project does not hold."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
import time
from pathlib import Path

from . import gitrepo
from .command_writes import command_writes
from .gitrepo import _common_git_dir, _worktrees
from .model import Actor, Event, Gap, Kind, Status, Timeline
from .shell import git_subcommand, inside, is_absolute, native_path, parse
from .stale import git_place
from .verdict import helper_work_gap, helper_work_uncompared_gap

_MAX_FILES, _MAX_BYTES, _MAX_COMMITS = 200, 1 << 20, 200
# what the whole look at the helpers' work trees may cost: git calls, and seconds
MAX_ASKS, MAX_SECONDS = 400, 10.0
# where Claude Code puts a helper's own work tree: the only place known by its name once the folder is gone
_OWN_PLACE = re.compile(r"(?:^|/)\.claude/worktrees/[^/]+(?=/)")
# a new file no commit holds that is a probe or a note, not work: a reviewer leaves these behind
_ASIDE = re.compile(r"(?:^|/)(?:test[_-][^/]*|[^/]*[_.-](?:test|spec)\.\w+|(?:repro|probe|scratch|tmp|temp|debug)[^/]*|[^/]*\.(?:md|txt|log|out|patch|diff))$",
                    re.IGNORECASE)


class _Spent(Exception):
    """The look at the helpers' work trees has used up what it may cost."""


class _Asker:
    """git for one whole look, with a bound on its calls and its time."""

    def __init__(self):
        """Start the count and the clock."""
        self.asks, self.until = 0, time.monotonic() + MAX_SECONDS

    def _spend(self, calls: int) -> None:
        """Count the calls about to be made; _Spent when they or the time go over the bound."""
        self.asks += calls
        if self.asks > MAX_ASKS or time.monotonic() > self.until:
            raise _Spent

    def ok(self, repo: Path, *args: str) -> str | None:
        """The answer, or None when git says no."""
        self._spend(1)
        return gitrepo._ok(repo, *args)

    def git(self, repo: Path, *args: str) -> str:
        """The answer; an error when git says no."""
        self._spend(1)
        return gitrepo.git(repo, *args)

    def show(self, repo: Path, rev: str, path: str) -> bytes | None:
        """A file at a commit; two calls."""
        self._spend(2)
        return gitrepo.show_file(repo, rev, path)

    def merged(self, repo: Path, *args: str):
        """A `git merge-file` run, whatever its exit code."""
        self._spend(1)
        return gitrepo._git(repo, ("merge-file", *args), False)


def helper_work_gaps(timeline: Timeline, top: Path, base: str | None) -> list[Gap]:
    """A gap for each helper's work tree whose work the project does not hold, naming the place and a few files. Work
    that was merged, squashed, cherry-picked or copied over is held, and so is a file the main agent then wrote itself."""
    root = os.path.realpath(top)
    wrote = {p for e in timeline.events if e.actor is Actor.SUBAGENT for p in _writes(e, timeline)}
    if not wrote:
        return []
    trees = {t for t in _worktrees(_common_git_dir(Path(root))) if os.path.isdir(t)} | {root}
    taken = {os.path.relpath(p, root).replace(os.sep, "/") for p in _main_edits(timeline) if inside(p, root)}
    ask, found, whole = _Asker(), {}, True
    try:
        for tree in sorted(trees - {root}):
            if any(_tree_of(path, trees) == tree for path in wrote):
                whole = _left(ask, Path(root), tree, taken, found.setdefault(tree, [])) and whole
        for place, paths in _gone(wrote).items():
            if base is not None:
                found[place] = _never_came(ask, Path(root), base, paths)
    except _Spent:
        whole = False  # what was compared until now stands; of the rest nothing is claimed
    gaps = [helper_work_gap(os.path.relpath(place, root) if inside(place, root) else place, tuple(files))
            for place, files in found.items() if files]
    return gaps if whole else [*gaps, helper_work_uncompared_gap()]


def _real(path, cwd: str | None) -> str | None:
    """A recorded path made absolute against cwd and resolved; None when it cannot be."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    if not is_absolute(path):
        if cwd is None or not is_absolute(cwd) or "\x00" in cwd:
            return None
        path = os.path.join(native_path(cwd), path)
    return os.path.realpath(native_path(path))


def _writes(event: Event, timeline: Timeline) -> list[str]:
    """The paths one event wrote; a commit counts as a write in its folder."""
    if event.kind is Kind.EDIT and event.status is not Status.FAILED:
        found = [_real(event.detail.get("path"), timeline.cwd)]
    elif event.kind is Kind.SHELL:
        found = []
        for command in parse(event.detail.get("command") or "", event.detail.get("cwd") or timeline.cwd):
            found += [_real(w, command.cwd) for w in (*command.writes, *command_writes(command.argv, command.cwd))]
            if git_subcommand(command.argv) == "commit":
                found.append(_real(git_place(command.argv, command.cwd), None))
    else:
        found = []
    return [p for p in found if p is not None]


def _main_edits(timeline: Timeline) -> set[str]:
    """The files the main agent wrote with an edit tool after a helper's first step."""
    started, found = False, set()
    for event in sorted(timeline.events, key=lambda e: e.seq):
        if event.actor is Actor.SUBAGENT:
            started = True
        elif started and event.actor is Actor.MAIN and event.kind is Kind.EDIT and event.status is not Status.FAILED \
                and (path := _real(event.detail.get("path"), timeline.cwd)) is not None:
            found.add(path)
    return found


def _tree_of(path: str, trees: set[str]) -> str | None:
    """The innermost of the work trees that holds the path."""
    return max((t for t in trees if inside(path, t)), key=len, default=None)


def _gone(wrote: set[str]) -> dict[str, list[str]]:
    """Per helper work tree that is no longer there, the paths a helper wrote in it, relative to it."""
    found: dict[str, list[str]] = {}
    for path in sorted(wrote):
        spelled = path.replace(os.sep, "/")
        if (m := _OWN_PLACE.search(spelled)) is not None and not os.path.exists(spelled[:m.end()]):
            found.setdefault(spelled[:m.end()], []).append(spelled[m.end() + 1:])
    return found


def _never_came(ask: _Asker, top: Path, base: str, paths: list[str]) -> list[str]:
    """The files of the base a removed work tree's helper changed, when the project has none of its changes: every one
    of them stands as it stood at the base, and no commit since touched one."""
    held = {p: data for p in dict.fromkeys(paths) if (data := ask.show(top, base, p)) is not None}
    if not held or ask.git(top, "log", "--format=%H", "--max-count=1", f"{base}..HEAD", "--", *held).strip():
        return []
    return list(held) if all(_read(top / p) == data for p, data in held.items()) else []


def _read(path: Path) -> bytes | None:
    """A plain file's content; None when it is absent, a link or too big."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _left(ask: _Asker, top: Path, tree: str, taken: set[str], left: list[str]) -> bool:
    """Put into left the files of a helper's work tree whose change since it parted from the project's HEAD the project
    lacks; False when there were too many files to compare them all."""
    there = Path(tree)
    head, tip = (ask.ok(r, "rev-parse", "--verify", "-q", "HEAD^{commit}") for r in (top, there))
    parted = ask.ok(top, "merge-base", head, tip) if head and tip else None
    if parted is None:
        return True
    names = ask.git(there, "diff", "--no-renames", "--name-only", "-z", parted, "--").split("\0")
    new = [p for p in ask.git(there, "ls-files", "-z", "--others", "--exclude-standard").split("\0") if not _ASIDE.search(p)]
    paths = [p for p in dict.fromkeys((*names, *new)) if p and p not in taken and not _alike(top / p, there / p)]
    for path in paths[:_MAX_FILES]:
        if not _held(ask, top, parted, path, there / path):
            left.append(path)
    return len(paths) <= _MAX_FILES


def _alike(ours: Path, theirs: Path) -> bool:
    """Whether the project's file reads the same as the helper's, or the helper's cannot be read, which says nothing."""
    data = _read(theirs)
    return data == _read(ours) or data is None and os.path.lexists(theirs)


def _held(ask: _Asker, top: Path, parted: str, path: str, there: Path) -> bool:
    """Whether the project has the helper's change to a file that reads differently: the helper left it as it was,
    joining the change in once more adds nothing, or a commit of the project once held just that file."""
    before, ours, theirs = ask.show(top, parted, path), _read(top / path), _read(there)
    if theirs == before:
        return True
    if theirs is None:
        return False
    if before is not None and ours is not None and _adds_nothing(ask, top, before, ours, theirs):
        return True
    rows = ask.git(top, "log", "--raw", "--no-abbrev", "--no-renames", "--format=", f"--max-count={_MAX_COMMITS}",
                   f"{parted}..HEAD", "--", path).splitlines()
    held = {row.split()[3] for row in rows if row.startswith(":") and len(row.split()) > 4}
    kind = hashlib.sha256 if len(parted) == 64 else hashlib.sha1
    return kind(b"blob %d\0" % len(theirs) + theirs).hexdigest() in held


def _adds_nothing(ask: _Asker, top: Path, before: bytes, ours: bytes, theirs: bytes) -> bool:
    """Whether a three-way merge of the helper's change into the project's file gives that file back."""
    with tempfile.TemporaryDirectory(prefix="session-verdict-helper-") as folder:
        copies = []
        for name, data in (("ours", ours), ("before", before), ("theirs", theirs)):
            copy = Path(folder, name)
            copy.write_bytes(data)
            copies.append(str(copy))
        merged = ask.merged(top, "-p", "-q", *copies)
    return merged.returncode == 0 and merged.stdout == ours
