"""Which recorded git commands may change a repo's code: read from argv, never run."""
from __future__ import annotations

import json
import os
import posixpath
from pathlib import Path

from .shell import bash_path, git_subcommand, inside, is_absolute, native_path

_GIT = json.loads(Path(__file__).with_name("data").joinpath("stale_git.json").read_text(encoding="utf-8"))
_MOVES_HEAD = frozenset(_GIT["moves_head"])
_WORKING_TREE = frozenset(_GIT["working_tree"])
_PATHSPEC_CAPABLE = frozenset(_GIT["pathspec_capable"])


def git_effect(argv: tuple[str, ...], sub: str, cwd: str | None, root: str) -> str | None:
    """None when the git command cannot change root's code; "changes" when it may; "moves_head" when only HEAD moves."""
    at = _subcommand_at(argv)
    if at is None:
        return None
    place = _git_place(argv, at, cwd)
    prefix = root.rstrip(os.sep) + os.sep
    if place is not None and place != root and not place.startswith(prefix) and not _linked_inside(place, root):
        return None
    args = argv[at + 1:]
    if _read_only(args, sub):
        return None
    if sub in _WORKING_TREE or (sub in _PATHSPEC_CAPABLE and _has_pathspec(args, sub)):
        return "changes"
    # these throw away uncommitted work with HEAD unmoved; the record cannot show the tree was clean, so they count
    if _given(args, _GIT["discards_working_tree"].get(sub, ())):
        return "changes"
    return "moves_head" if sub in _MOVES_HEAD else None


def new_branch_here(argv: tuple[str, ...], sub: str) -> bool:
    """Whether a switch or checkout only makes a new branch where HEAD already is: no start point, nothing forced."""
    at = _subcommand_at(argv)
    words = [] if at is None else [a for a in argv[at + 1:] if a not in ("-q", "--quiet")]
    flags = {"switch": ("-c", "--create"), "checkout": ("-b",)}.get(sub, ())
    return len(words) == 2 and words[0] in flags and not words[1].startswith("-")


def _linked_inside(place: str, root: str) -> bool:
    """Whether place is root or below it once links are followed on both sides (a repo reached through a link)."""
    real, real_root = os.path.realpath(native_path(place)), os.path.realpath(native_path(root))
    return inside(real, real_root)


def _given(args: tuple[str, ...], options) -> bool:
    """Whether any of the options appears in args, alone or as `--option=value`."""
    return any(arg == o or arg.startswith(o + "=") for arg in args for o in options)


def _subcommand_at(argv: tuple[str, ...]) -> int | None:
    """The index of git's subcommand in argv; None when it holds none (`git --version`)."""
    return next((k - 1 for k in range(1, len(argv) + 1) if git_subcommand(argv[:k]) is not None), None)


def _git_place(argv: tuple[str, ...], at: int, cwd: str | None) -> str | None:
    """The folder git runs in: the command's cwd moved by each `-C`; None when unknown. On Windows, in Git Bash's spelling."""
    place = cwd if cwd is not None and is_absolute(cwd) else None
    i = 1
    while i < at:
        if _given(argv[i:i + 1], _GIT["unknown_place_options"]):
            return None
        if argv[i] == _GIT["directory_option"] and i + 1 < at:
            value = bash_path(argv[i + 1])
            place = value if is_absolute(value) else posixpath.join(place, value) if place is not None else None
            place = posixpath.normpath(place) if place is not None else None
            i += 1
        i += 1
    return place


def _read_only(args: tuple[str, ...], sub: str) -> bool:
    """Whether the git command is a form that only reads, such as `stash list` or `apply --check`."""
    form = _GIT["read_only"].get(sub, {})
    first = next((arg for arg in args if not arg.startswith("-")), None)
    if first in form.get("first_operand", ()):
        return True
    return _given(args, form.get("any_option", ())) and not _given(args, form.get("unless_option", ()))


def _has_pathspec(args: tuple[str, ...], sub: str) -> bool:
    """Whether a checkout or reset names paths; unsure (one operand shaped like a path) leans to yes."""
    if _given(args, _GIT["no_pathspec_options"][sub]):
        return False  # git's grammar takes no pathspec in these forms
    if _given(args, _GIT["pathspec_options"]):
        return True
    operands = [arg for arg in args if not arg.startswith("-")]
    return len(operands) > 1 or any(mark in arg for arg in operands for mark in _GIT["path_marks"])


def git_place(argv: tuple[str, ...], cwd: str | None) -> str | None:
    """The folder a git command runs in, its cwd moved by each `-C`; None when unknown or there is no subcommand."""
    at = _subcommand_at(argv)
    return None if at is None else _git_place(argv, at, cwd)


def may_rewrite(argv: tuple[str, ...], cwd: str | None, root: str) -> bool:
    """Whether a command is a git command that may write files of root's work tree, changed or not. After one, a file's
    time does not say when its content was made."""
    sub = git_subcommand(argv)
    return sub is not None and git_effect(argv, sub, cwd, root) is not None
