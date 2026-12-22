"""The projects lying directly in a start folder that is in no git project, for the SessionStart hook (SV-START).

One level only, in the order of names, and the same safety as a start inside a project: a config that can run a program
leaves the project out, a link is not followed, only the user's own folders and files count.

Two passes. The first starts no git: each project's commit, branch and reflog length are read from git's own files
(HEAD, the loose ref or packed-refs, logs/HEAD), the git dir found as the config guard finds it; anything unusual
(reftable, a link, a line that does not parse, a file over its cap) leaves the project out. The second asks `git
status` for `dirty`, with git found outside the folder and every project, only while the budget lasts; a project it did
not ask records null, which is "not known".
"""
from __future__ import annotations

import contextlib
import os
import re
import stat
import time
from pathlib import Path

from . import fsops, gitrepo

FIRST_SECONDS = 1.5  # the first pass's own deadline
DIRTY_SECONDS = 0.45  # from the scan's start: `dirty` is asked only in what is left of this, for all projects
_LEAST = 0.05  # no git is started with less than this left
_SMALL = 4096  # HEAD and a loose ref
_PACKED = 8 * 1024 * 1024
_OID = re.compile(r"[0-9a-f]{40}")
_PART = re.compile(r"[^./\\\x00-\x20~^:?*\[][^/\\\x00-\x20~^:?*\[]*")


class _Odd(Exception):
    """Something in git's files that this does not read."""


def _own(path: str, info: os.stat_result) -> bool:
    """Whether the folder (or the .git entry) at path, with lstat result info, is the user's own."""
    if os.name != "nt":
        return fsops.mine(info)
    if stat.S_ISDIR(info.st_mode):
        return fsops.owned_by_me(path)
    # owned_by_me(path) opens a folder, so a worktree's `.git` file is opened as the file it is
    fd = fsops.open_regular(path)
    try:
        return fsops.mine(info, fd)
    finally:
        os.close(fd)


def _find(folder: str, end: float, most: int) -> tuple[list[str], int]:
    """(the first `most` folders in folder that hold a .git and may be looked at, how many hold a .git in all)."""
    chosen: list[str] = []
    held = 0
    for name in sorted(os.listdir(folder)):
        if time.monotonic() >= end:
            break  # the rest is not looked at, so it cannot be counted
        path = os.path.join(folder, name)
        dotgit = os.path.join(path, ".git")
        try:
            info = os.lstat(path)
            if fsops.is_link(info) or not stat.S_ISDIR(info.st_mode):
                continue
            git_info = os.lstat(dotgit)
        except OSError:
            continue
        held += 1
        with contextlib.suppress(OSError):  # an owner that cannot be read leaves this one out, not the rest
            if held <= most and not fsops.is_link(git_info) and _own(path, info) and _own(dotgit, git_info):
                chosen.append(path)
    return chosen, held


def _plain(root: str, name: str, cap: int) -> bytes | None:
    """The bytes of the file `name` (with "/") below root; None when it is not there. No link is followed on the way,
    and only a plain file of the user's own within cap is read: anything else raises."""
    path = root
    parts = name.split("/")
    for i, part in enumerate(parts):
        path = os.path.join(path, part)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        if fsops.is_link(info) or not (stat.S_ISREG if i == len(parts) - 1 else stat.S_ISDIR)(info.st_mode):
            raise _Odd(name)
    fd = fsops.open_regular(path)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > cap or not fsops.mine(info, fd):
            raise _Odd(name)
        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(cap + 1)
    finally:
        os.close(fd)
    if len(data) > cap:
        raise _Odd(name)
    return data


def _commit(gitdir: str, common: str) -> tuple[str, str | None]:
    """(the commit HEAD is at, the branch or None when detached); raises when git's files do not plainly say."""
    head = (_plain(gitdir, "HEAD", _SMALL) or b"").decode("utf-8").rstrip("\r\n")
    if _OID.fullmatch(head):
        return head, None
    ref = head.removeprefix("ref: ")
    parts = ref.split("/")
    if ref == head or parts[:2] != ["refs", "heads"] or len(parts) < 3 or not all(
            _PART.fullmatch(p) and ".." not in p for p in parts):
        raise _Odd("HEAD")
    loose = _plain(common, ref, _SMALL)
    if loose is not None:
        oid = loose.decode("ascii").rstrip("\r\n")
    else:
        lines = (_plain(common, "packed-refs", _PACKED) or b"").decode("utf-8", errors="surrogateescape").split("\n")
        oid = next((line.partition(" ")[0] for line in lines if line.partition(" ")[2].rstrip("\r") == ref), "")
    if not _OID.fullmatch(oid):
        raise _Odd(ref)  # no commit yet, another object format, or not a ref's content
    return oid, "/".join(parts[2:])


def _reflog_count(gitdir: str) -> int | None:
    """HEAD's reflog entries as `rev-list -g --count` counts them: one a line, but not one that names no commit. None
    when HEAD has no log of its own: git then counts another ref's."""
    data = _plain(gitdir, "logs/HEAD", gitrepo._LOG_MAX)
    if not data:
        return None
    count = 0
    for line in data.decode("utf-8", errors="replace").split("\n"):
        if not line:
            continue
        found = gitrepo._LOG_LINE.fullmatch(line.rstrip("\r"))
        if found is None:
            raise _Odd("logs/HEAD")
        count += set(found.group("new")) != {"0"}
    return count


def _entry(path: str, end: float) -> dict | None:
    """The record's entry, `dirty` not yet known, for the project whose top is path; None, or an error, when it is
    left out."""
    top = Path(path).resolve()
    if time.monotonic() >= end or gitrepo.config_guard(top) is not None:
        return None
    gitdir = gitrepo._gitdirs(top)[0]
    if not gitrepo._surely_valid(gitdir):
        return None
    common = gitrepo._common_dir(gitdir)
    if os.path.lexists(os.path.join(common, "reftable")):
        return None
    head, branch = _commit(gitdir, common)
    return {"top": os.path.realpath(path), "git_common_dir": os.path.realpath(common), "head": head, "branch": branch,
            "reflog_count": _reflog_count(gitdir), "dirty": None}


def _dirty(path: str, end: float) -> bool:
    """Whether git sees uncommitted work in the project; raises when it cannot say by `end`."""
    left = end - time.monotonic()
    if left < _LEAST:
        raise TimeoutError
    gitrepo._TIMEOUT = left  # also the time of the shallow file's own questions
    return bool(gitrepo.git(Path(path), "status", "--porcelain", "--ignore-submodules=all").strip())


def _index_size(entry: dict) -> int:
    """The size of the project's index, so the cheap ones are asked first."""
    with contextlib.suppress(OSError, ValueError, IndexError, gitrepo._Bad):
        return os.lstat(os.path.join(gitrepo._gitdirs(Path(entry["top"]))[0], "index")).st_size
    return 0


def _ask_dirty(folder: Path, entries: list[dict], chosen: list[str], end: float) -> None:
    """Fill in `dirty` where the time allows; git and PATH lie outside the folder and every project looked at."""
    if not entries or end - time.monotonic() < _LEAST:
        return
    also = tuple(Path(p) for p in chosen)
    exe = gitrepo.git_exe(folder, also)
    path_before, timeout_before = os.environ.get("PATH"), gitrepo._TIMEOUT
    os.environ["PATH"] = os.path.dirname(exe) + os.pathsep + gitrepo.absolute_path(folder, also)
    try:
        for entry in sorted(entries, key=_index_size):
            with contextlib.suppress(Exception):  # not asked, or git could not say: stays null
                entry["dirty"] = _dirty(entry["top"], end)
    finally:
        gitrepo._TIMEOUT = timeout_before
        if path_before is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = path_before


def _tried(path: str, end: float) -> dict | None:
    """_entry, with None for anything that stops it: that project is then left out."""
    with contextlib.suppress(Exception):
        return _entry(path, end)
    return None


def projects(folder: Path, clock, most: int) -> tuple[list[dict], int]:
    """(an entry for each project directly in folder, how many projects there are left out); never raises for one
    project. `clock` is the hook's deadline, which both passes stay inside."""
    began = time.monotonic()
    entries: list[dict] = []
    held = 0
    with contextlib.suppress(Exception):  # the hook never fails: what was read before an error is kept
        first = min(clock.end, began + FIRST_SECONDS)
        chosen, held = _find(str(folder), first, most)
        entries.extend(e for e in (_tried(p, first) for p in chosen) if e is not None)
        _ask_dirty(folder, entries, chosen, min(clock.end, began + DIRTY_SECONDS))
    return entries, held - len(entries)
