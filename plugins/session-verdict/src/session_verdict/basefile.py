"""The recorder: what a SessionStart hook writes so a later check has a recorded base to read.

`record-base` reads the hook's JSON from stdin and writes `base.json` once into the session's state folder (the one the
check writes its report to), or, when `base.json` is already there, appends one line to `base-events.jsonl`. It prints
nothing, because a hook's stdout enters the model's context, and it returns 0 on every path, because a failing
SessionStart hook is only a non-blocking error. Nothing here is read by `check` yet. The file is "recorded by the hook":
the agent's shell can rewrite it, so it is never independent.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import BinaryIO

from .cli import _open_state, _open_state_root, _out_dir, _vet_state
from .gitrepo import GitError, GitTooOld, git, iso, require_git
from .locate import valid_session_id

SCHEMA = 1
BASE_NAME = "base.json"
EVENTS_NAME = "base-events.jsonl"
_LIMITS = json.loads(Path(__file__).with_name("data").joinpath("limits.json").read_text(encoding="utf-8"))
MAX_INPUT = _LIMITS["max_hook_input_bytes"]
MAX_CHARS = _LIMITS["max_base_field_chars"]
MAX_REPOS = _LIMITS["max_base_repos"]
MAX_FILE = _LIMITS["max_base_file_bytes"]
MAX_EVENTS = _LIMITS["max_base_events_bytes"]
_SOURCE = re.compile(r"[a-z_]{1,32}")
_HEX40 = re.compile(r"[0-9a-f]{40}")
_KEY = re.compile(r"[A-Za-z0-9._-]{1,64}")

# the only texts a `note` can hold; none carries text from git or from the repo, except a vetted config key
NOTE_NOT_REPO = "cwd is not inside a git work tree"
NOTE_NO_COMMITS = "the repo has no commits yet"
NOTE_GIT_FAILED = "git could not be run or failed"
NOTE_GIT_OLD = "git is older than the version this needs"
NOTE_UNSAFE = "repo config can run programs"


def _text(value, limit: int = MAX_CHARS) -> str | None:
    """value when it is a non-empty string within limit characters with no NUL; else None."""
    return value if isinstance(value, str) and 0 < len(value) <= limit and "\0" not in value else None


def _read_input(stream: BinaryIO) -> dict | None:
    """The hook input as a dict, or None when it is too large, not JSON, or not an object."""
    data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        return None
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _hook(raw: dict) -> dict | None:
    """The fields the recorder uses, each checked; None when any required one is missing or unusable."""
    session_id, source, cwd = raw.get("session_id"), raw.get("source"), _text(raw.get("cwd"))
    if raw.get("hook_event_name") != "SessionStart" or not isinstance(session_id, str) or not valid_session_id(session_id):
        return None
    if not isinstance(source, str) or not _SOURCE.fullmatch(source) or cwd is None or not os.path.isabs(cwd):
        return None
    return {"session_id": session_id, "source": source, "cwd": cwd, "transcript_path": _text(raw.get("transcript_path"))}


def _repo_entry(cwd: Path) -> tuple[dict | None, str | None]:
    """(entry, None) for the repo of cwd, or (None, why not) when it has none or git cannot be run safely.

    Every call goes through gitrepo.git: the repo's config is read as text first and refused when a key could run a
    program, and the fixed command-line config turns off fsmonitor and hooks, so nothing from the repo runs.
    """
    try:
        require_git(cwd)
        if git(cwd, "rev-parse", "--is-inside-work-tree", check=False).strip() != "true":
            return None, NOTE_NOT_REPO
        top = git(cwd, "rev-parse", "--show-toplevel").rstrip("\n")
        common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\n")
        head = git(cwd, "rev-parse", "--verify", "-q", "HEAD^{commit}", check=False).strip()
        if not _HEX40.fullmatch(head):
            return None, NOTE_GIT_FAILED if head else NOTE_NO_COMMITS
        branch = git(cwd, "symbolic-ref", "-q", "--short", "HEAD", check=False).strip() or None
        count = git(cwd, "rev-list", "-g", "--count", "HEAD", check=False).strip()
        dirty = bool(git(cwd, "status", "--porcelain", "--ignore-submodules=all").strip())
    except GitTooOld:
        return None, NOTE_GIT_OLD
    except GitError as exc:
        key = getattr(exc, "key", None)
        return None, f"{NOTE_UNSAFE} ({key})" if isinstance(key, str) and _KEY.fullmatch(key) else NOTE_GIT_FAILED
    except (OSError, ValueError):
        return None, NOTE_GIT_FAILED
    if not top or not common or not count.isdigit():
        return None, NOTE_GIT_FAILED
    return {"top": os.path.realpath(top), "git_common_dir": os.path.realpath(common), "head": head, "branch": branch,
            "reflog_count": int(count), "dirty": dirty}, None


def _now() -> str:
    """The time now as ISO 8601 UTC with a Z."""
    return iso(time.time())


def _base_bytes(hook: dict, repos: list[dict], note: str | None, at: str) -> bytes:
    """The exact bytes of base.json: a fixed key order, one line, `note` present only when `repos` is empty."""
    body: dict = {"schema": SCHEMA, "session_id": hook["session_id"], "source": hook["source"], "at": at,
                  "repos": repos[:MAX_REPOS]}
    if not repos:
        body["note"] = note
    body["cwd"] = hook["cwd"]
    body["transcript_path"] = hook["transcript_path"]
    return (json.dumps(body, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def _event_bytes(hook: dict, repos: list[dict], at: str) -> bytes:
    """One line for base-events.jsonl: the later firing's source, time and head."""
    head = repos[0]["head"] if repos else None
    body = {"schema": SCHEMA, "session_id": hook["session_id"], "source": hook["source"], "at": at, "head": head}
    return (json.dumps(body, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def _create_once(folder: int, data: bytes) -> bool:
    """Create base.json with `data`, mode 0600, only if nothing is there (a link there counts); True when created."""
    try:
        fd = os.open(BASE_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return True


def _append_event(folder: int, line: bytes) -> None:
    """Append one line to base-events.jsonl: never through a link, only to a file of the user's own, within a cap."""
    fd = os.open(EVENTS_NAME, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        info = os.fstat(fd)
        own = not hasattr(os, "getuid") or info.st_uid == os.getuid()
        if stat.S_ISREG(info.st_mode) and own and info.st_size + len(line) <= MAX_EVENTS:
            os.write(fd, line)
    finally:
        os.close(fd)


def record(stream: BinaryIO) -> None:
    """Read one SessionStart input from stream and write base.json once, or append an event; may raise."""
    raw = _read_input(stream)
    hook = _hook(raw) if raw is not None else None
    if hook is None:
        return
    cwd = Path(hook["cwd"])
    if not cwd.is_dir():
        return
    entry, note = _repo_entry(cwd)
    repos = [entry] if entry is not None else []
    at = _now()
    target = _out_dir(None, hook["session_id"])
    shown = target.parent.parent
    root_fd = _open_state_root(shown, cwd)
    try:
        _vet_state(shown, target.parts[-2:])
        folder = _open_state(root_fd, shown, target.parts[-2:])
    finally:
        os.close(root_fd)
    try:
        data = _base_bytes(hook, repos, note, at)
        if len(data) <= MAX_FILE and not _create_once(folder, data):
            _append_event(folder, _event_bytes(hook, repos, at))
    finally:
        os.close(folder)


def run(stream: BinaryIO | None = None) -> int:
    """The record-base command: record, print nothing to stdout or stderr, and return 0 whatever happens."""
    # a hook must never fail the session, and there is nowhere safe to say why, so every error is dropped
    with contextlib.suppress(BaseException):
        record(sys.stdin.buffer if stream is None else stream)
    return 0
