"""Work a helper agent did in a work tree of its own (`git worktree`) that the checked project does not hold."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from .command_writes import command_writes
from .gitrepo import _common_git_dir, _git, _ok, _worktrees, git, show_file
from .model import Actor, Event, Gap, Kind, Status, Timeline
from .shell import git_subcommand, inside, is_absolute, native_path, parse
from .stale import git_place
from .verdict import helper_work_gap

_MAX_FILES, _MAX_BYTES, _MAX_COMMITS = 200, 1 << 20, 200
# where Claude Code puts a helper's own work tree: the only place known by its name once the folder is gone
_OWN_PLACE = re.compile(r"(?:^|/)\.claude/worktrees/[^/]+(?=/)")
# a new file no commit holds that is a probe or a note, not work: a reviewer leaves these behind
_ASIDE = re.compile(r"(?:^|/)(?:test[_-][^/]*|[^/]*[_.-](?:test|spec)\.\w+|(?:repro|probe|scratch|tmp|temp|debug)[^/]*|[^/]*\.(?:md|txt|log|out|patch|diff))$",
                    re.IGNORECASE)


def helper_work_gaps(timeline: Timeline, top: Path, base: str | None) -> list[Gap]:
    """A gap for each helper's work tree whose work the project does not hold, naming the place and a few files. Work
    that was merged, squashed, cherry-picked or copied over is held, and so is a file the main agent then wrote itself."""
    root = os.path.realpath(top)
    wrote = {p for e in timeline.events if e.actor is Actor.SUBAGENT for p in _writes(e, timeline)}
    if not wrote:
        return []
    trees = {t for t in _worktrees(_common_git_dir(Path(root))) if os.path.isdir(t)} | {root}
    taken = {os.path.relpath(p, root).replace(os.sep, "/") for p in _main_edits(timeline) if inside(p, root)}
    found: dict[str, list[str]] = {}
    for tree in sorted(trees - {root}):
        if any(_tree_of(path, trees) == tree for path in wrote) and (left := _left(Path(root), tree, taken)):
            found[tree] = left
    for place, paths in _gone(wrote).items():
        if base is not None and (left := _never_came(Path(root), base, paths)):
            found[place] = left
    return [helper_work_gap(os.path.relpath(place, root) if inside(place, root) else place, tuple(files))
            for place, files in found.items()]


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


def _never_came(top: Path, base: str, paths: list[str]) -> list[str]:
    """The files of the base a removed work tree's helper changed, when the project has none of its changes: every one
    of them stands as it stood at the base, and no commit since touched one."""
    held = [p for p in dict.fromkeys(paths) if show_file(top, base, p) is not None]
    if not held or len(held) > _MAX_FILES or git(top, "log", "--format=%H", f"{base}..HEAD", "--", *held).strip():
        return []
    return held if all(_read(top / p) == show_file(top, base, p) for p in held) else []


def _read(path: Path) -> bytes | None:
    """A plain file's content; None when it is absent, a link or too big."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _left(top: Path, tree: str, taken: set[str]) -> list[str]:
    """The files of a helper's work tree whose change since it parted from the project's HEAD the project lacks."""
    there = Path(tree)
    head, tip = (_ok(r, "rev-parse", "--verify", "-q", "HEAD^{commit}") for r in (top, there))
    parted = _ok(top, "merge-base", head, tip) if head and tip else None
    if parted is None:
        return []
    names = git(there, "diff", "--no-renames", "--name-only", "-z", parted, "--").split("\0")
    new = [p for p in git(there, "ls-files", "-z", "--others", "--exclude-standard").split("\0") if not _ASIDE.search(p)]
    left = []
    for path in [p for p in dict.fromkeys((*names, *new)) if p][:_MAX_FILES]:
        if path not in taken and not _held(top, parted, path, there / path):
            left.append(path)
    return left


def _held(top: Path, parted: str, path: str, there: Path) -> bool:
    """Whether the project has the helper's change to the file: it reads the same, joining the change in once more adds
    nothing, or a commit of the project once held just that file. A file that cannot be read says nothing."""
    before, ours, theirs = show_file(top, parted, path), _read(top / path), _read(there)
    if theirs in (ours, before) or theirs is None and os.path.lexists(there):
        return True
    if theirs is None:
        return False
    if before is not None and ours is not None and _adds_nothing(top, before, ours, theirs):
        return True
    commits = git(top, "log", "--format=%H", f"--max-count={_MAX_COMMITS}", f"{parted}..HEAD", "--", path).split()
    return any(show_file(top, c, path) == theirs for c in commits)


def _adds_nothing(top: Path, before: bytes, ours: bytes, theirs: bytes) -> bool:
    """Whether a three-way merge of the helper's change into the project's file gives that file back."""
    with tempfile.TemporaryDirectory(prefix="session-verdict-helper-") as folder:
        copies = []
        for name, data in (("ours", ours), ("before", before), ("theirs", theirs)):
            copy = Path(folder, name)
            copy.write_bytes(data)
            copies.append(str(copy))
        merged = _git(top, ("merge-file", "-p", "-q", *copies), False)
    return merged.returncode == 0 and merged.stdout == ours

