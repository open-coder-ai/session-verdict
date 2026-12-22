"""The projects lying directly in a start folder that is in no git project, for the SessionStart hook (SV-START).

One level only, in the order of names, and the same safety as a start inside a project: git is found outside the
folder and every project looked at, every call goes through `gitrepo.git` (which refuses a config that can run a
program), a link is not followed, and only the user's own folders count. Two git calls a project: `status` gives the
commit, the branch and whether work is uncommitted, `rev-list` the reflog's length. The project's top is the folder
itself and its common git dir is read from git's own files, as the config guard reads them.
"""
from __future__ import annotations

import contextlib
import os
import stat
import time
from pathlib import Path

from . import fsops, gitrepo

_STATUS = ("status", "--porcelain=v2", "--branch", "--ignore-submodules=all")


def _own(path: str, info: os.stat_result) -> bool:
    """Whether the folder (or the .git entry) at path, with lstat result info, is the user's own."""
    if os.name == "nt":
        return fsops.owned_by_me(path)
    return fsops.mine(info)


def _find(folder: str, clock, most: int) -> tuple[list[str], int]:
    """(the first `most` folders in folder that hold a .git and may be looked at, how many hold a .git in all)."""
    chosen: list[str] = []
    held = 0
    for name in sorted(os.listdir(folder)):
        if time.monotonic() >= clock.end:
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
        if held <= most and not fsops.is_link(git_info) and _own(path, info) and _own(dotgit, git_info):
            chosen.append(path)
    return chosen, held


def _entry(path: str, clock) -> dict | None:
    """The record's entry for the project whose top is path; None when git does not give all of it."""
    top = Path(path)

    def run(*args: str) -> str:
        gitrepo._TIMEOUT = clock.left()  # also the time of the shallow file's own questions
        return gitrepo.git(top, *args)

    facts, dirty = {}, False
    for line in run(*_STATUS).splitlines():
        if line.startswith("# "):
            key, _, value = line[2:].partition(" ")
            facts[key] = value
        else:
            dirty = True
    head, branch = facts.get("branch.oid", ""), facts.get("branch.head", "")
    if len(head) != 40 or not set(head) <= set("0123456789abcdef"):
        return None  # no commit yet
    count = run("rev-list", "-g", "--count", "HEAD").strip()
    if not count.isdigit():
        return None
    common = gitrepo._gitdirs(top.resolve())[-1]
    return {"top": os.path.realpath(path), "git_common_dir": os.path.realpath(common), "head": head,
            "branch": None if branch == "(detached)" else branch, "reflog_count": int(count), "dirty": dirty}


def _tried(path: str, clock) -> dict | None:
    """_entry, with None for a refused config, a git error or the deadline: that project is then left out."""
    with contextlib.suppress(Exception):
        clock.left()
        return _entry(path, clock)
    return None


def projects(folder: Path, clock, most: int) -> tuple[list[dict], int]:
    """(an entry for each project directly in folder, how many projects there are left out); never raises for one
    project. `clock` is the hook's deadline: what it does not leave time for is left out."""
    entries: list[dict] = []
    held = 0
    path_before, timeout_before = os.environ.get("PATH"), gitrepo._TIMEOUT
    try:
        with contextlib.suppress(Exception):  # the hook never fails: what was read before an error is kept
            chosen, held = _find(str(folder), clock, most)
            if chosen:
                also = tuple(Path(p) for p in chosen)
                exe = gitrepo.git_exe(folder, also)
                # one git for every project, and no PATH entry inside the folder or any of them for what it starts
                os.environ["PATH"] = os.path.dirname(exe) + os.pathsep + gitrepo.absolute_path(folder, also)
            entries.extend(e for e in (_tried(p, clock) for p in chosen) if e is not None)
    finally:
        gitrepo._TIMEOUT = timeout_before
        if path_before is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = path_before
    return entries, held - len(entries)
