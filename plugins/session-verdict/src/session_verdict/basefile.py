"""The recorder and the reader of the session's recorded base: what a SessionStart hook writes, and what `check` reads.

`record-base` reads the hook's JSON from stdin and writes `base.json` once into the session's state folder (the one the
check writes its report to), or, when `base.json` is already there, appends one line to `base-events.jsonl`. A start in
a folder that is in no git project records the projects lying directly in it (`start_above`). It prints
nothing on stdout, because a hook's stdout enters the model's context, and it returns 0 on every path, because a failing
SessionStart hook is only a non-blocking error. `check` reads the file back with `read_record` (further down). The file
is "recorded by the hook": the agent's shell can rewrite it, so it is never independent; only a typed `--base <sha>` is.

The whole command runs under one deadline (`base_seconds`), covering the stdin read and every git call, and it never
opens an existing file in a way that can block (a FIFO planted at `base-events.jsonl` is skipped, not waited on).
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import select
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import BinaryIO

from . import fsops, start_above

SCHEMA = 1
BASE_NAME = "base.json"
EVENTS_NAME = "base-events.jsonl"
_DEFAULTS = {"max_hook_input_bytes": 1048576, "max_base_field_chars": 4096, "max_base_repos": 40,
             "max_base_file_bytes": 65536, "max_base_events_bytes": 1048576, "base_seconds": 5}


def _limits() -> dict:
    """The recorder's caps from data/limits.json; a file that is missing, broken or short of a key gives the defaults."""
    found: dict = {}
    with contextlib.suppress(OSError, ValueError, RecursionError):
        loaded = json.loads(Path(__file__).with_name("data").joinpath("limits.json").read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            found = loaded
    return {k: found[k] if isinstance(found.get(k), (int, float)) and not isinstance(found.get(k), bool)
            and found[k] > 0 else v for k, v in _DEFAULTS.items()}


_LIMITS = _limits()
MAX_INPUT = int(_LIMITS["max_hook_input_bytes"])
MAX_CHARS = int(_LIMITS["max_base_field_chars"])
MAX_REPOS = int(_LIMITS["max_base_repos"])
MAX_FILE = int(_LIMITS["max_base_file_bytes"])
MAX_EVENTS = int(_LIMITS["max_base_events_bytes"])
SECONDS = float(_LIMITS["base_seconds"])
_SOURCE = re.compile(r"[a-z_]{1,32}")
_HEX40 = re.compile(r"[0-9a-f]{40}")
_KEY = re.compile(r"[A-Za-z0-9._-]{1,64}")

_HEAD_COMMIT = "HEAD^{commit}"
# the only texts a `note` can hold; none carries text from git or from the repo, except a vetted config key
NOTE_NOT_REPO = "the folder is not inside a git project"
NOTE_NO_COMMITS = "the project has no commits yet"
NOTE_GIT_FAILED = "git could not be run or failed"
NOTE_GIT_OLD = "git is older than the version this needs"
NOTE_UNSAFE = "the project's git settings can run programs"
NOTE_TIMEOUT = "git did not finish in time"
NOTE_CUT = "details dropped to fit the size limit"
NOTE_LEFT = "git projects in the folder left out"


class _Late(Exception):
    """The command's deadline has passed."""


class _Clock:
    """One deadline for the whole command."""

    def __init__(self, seconds: float):
        """Start the clock now."""
        self.end = time.monotonic() + seconds

    def left(self) -> float:
        """Seconds left; raises when none are."""
        left = self.end - time.monotonic()
        if left <= 0:
            raise _Late
        return left


def _text(value, limit: int | None = None) -> str | None:
    """value when it is a non-empty string within limit characters with no NUL; else None."""
    limit = MAX_CHARS if limit is None else limit
    return value if isinstance(value, str) and 0 < len(value) <= limit and "\0" not in value else None


def _read_all(stream: BinaryIO, clock: _Clock) -> bytes | None:
    """Up to MAX_INPUT + 1 bytes from stream before the deadline; None when the deadline passes first.

    A stream with a descriptor is read with select (on Windows by a reader thread, because select takes sockets only
    there), so a stdin that is held open and never closed cannot block past the deadline.
    """
    try:
        fd = stream.fileno()
    except (OSError, ValueError, AttributeError):
        return stream.read(MAX_INPUT + 1)
    if os.name == "nt":
        return _read_threaded(fd, clock)
    chunks, size = [], 0
    while size <= MAX_INPUT:
        ready, _, _ = select.select([fd], [], [], clock.left())
        if not ready:
            return None
        data = os.read(fd, 65536)
        if not data:
            break
        chunks.append(data)
        size += len(data)
    return b"".join(chunks)


def _read_threaded(fd: int, clock: _Clock) -> bytes | None:
    """Up to MAX_INPUT + 1 bytes from fd before the deadline, read by a daemon thread; None when the deadline passes
    first or the read fails. The thread is left behind when the deadline passes: the hook is a one-shot process, and
    a daemon thread does not keep it alive."""
    chunks: list[bytes] = []
    state = {"size": 0, "failed": False}
    done = threading.Event()

    def pump() -> None:
        try:
            while state["size"] <= MAX_INPUT:
                data = os.read(fd, 65536)
                if not data:
                    break
                chunks.append(data)
                state["size"] += len(data)
        except OSError:
            state["failed"] = True
        finally:
            done.set()

    threading.Thread(target=pump, daemon=True).start()
    if not done.wait(clock.left()) or state["failed"]:
        return None
    return b"".join(chunks)


def _read_input(stream: BinaryIO, clock: _Clock) -> dict | None:
    """The hook input as a dict, or None when it is too large, late, not JSON, or not an object."""
    data = _read_all(stream, clock)
    if data is None or len(data) > MAX_INPUT:
        return None
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


_EVENT_KEYS = ("hook_event_name", "hookEventName", "event", "event_type", "hookName")
_AGENT = re.compile(r"[a-z_]{1,32}")
_SLASH_DRIVE = re.compile(r"/[A-Za-z]:")
CLAUDE = "claude_code"


def _adapters() -> dict:
    """The adapters in data/hook_adapters.json; empty when the file is missing or broken, so only Claude Code's own
    payload is then accepted."""
    with contextlib.suppress(OSError, ValueError, RecursionError):
        loaded = json.loads(Path(__file__).with_name("data").joinpath("hook_adapters.json").read_text(encoding="utf-8"))
        found = loaded.get("adapters") if isinstance(loaded, dict) else None
        if isinstance(found, dict):
            return {k: v for k, v in found.items() if isinstance(k, str) and _AGENT.fullmatch(k) and isinstance(v, dict)}
    return {}


_ADAPTERS = _adapters()


def _dig(raw: dict, path):
    """The value at path (names and list positions) in raw, or None."""
    if not isinstance(path, list) or not path:
        return None
    value = raw
    for step in path:
        if isinstance(step, str) and isinstance(value, dict):
            value = value.get(step)
        elif isinstance(step, int) and not isinstance(step, bool) and isinstance(value, list) and 0 <= step < len(value):
            value = value[step]
        else:
            return None
    return value


def _which(raw: dict) -> str | None:
    """The one agent whose payload shape raw has: Claude Code's when it has hook_event_name and session_id and no
    other agent's tell-tale field, else the one adapter whose `detect` fields are all there and `forbid` fields are
    not; None when none or more than one fits."""
    tells = {k for a in _ADAPTERS.values() for k in a.get("detect", []) if isinstance(k, str)} - {"session_id"}
    fits = [CLAUDE] if "hook_event_name" in raw and "session_id" in raw and not tells.intersection(raw) else []
    for name, spec in _ADAPTERS.items():
        detect, forbid = spec.get("detect"), spec.get("forbid", [])
        if isinstance(detect, list) and isinstance(forbid, list) and detect and all(k in raw for k in detect) \
                and not any(k in raw for k in forbid):
            fits.append(name)
    return fits[0] if len(fits) == 1 else None


def _vendor(raw: dict, agent: str) -> dict | None:
    """The hook fields of a non-Claude payload, mapped by the adapter; None when anything does not fit.

    It refuses a payload with an event-name field the adapter does not list, event-name fields that disagree, a
    session id that two id fields give differently, and a cwd that is missing, not text, not absolute or a link.
    """
    spec = _ADAPTERS[agent]
    present = [k for k in _EVENT_KEYS if k in raw]
    events = spec.get("event")
    implied = None
    if events is None:
        if any(not isinstance(raw[k], str) or raw[k].casefold() != "sessionstart" for k in present):
            return None
    else:
        fields = events.get("fields") if isinstance(events, dict) else None
        if not isinstance(fields, dict) or not present or any(k not in fields for k in present):
            return None
        seen = set()
        for k in present:
            value = raw[k]
            if not isinstance(value, str) or value not in fields[k]:
                return None
            seen.add(fields[k][value])
        if len(seen) != 1:
            return None
        implied = seen.pop()
    ids = {raw[k] for k in spec.get("session_id", []) if k in raw}
    if len(ids) != 1:
        return None
    session_id = ids.pop()
    src = spec.get("source") or {}
    source = implied or (raw.get(src["field"]) if src.get("field") else None) or src.get("default")
    cwd = _text(_dig(raw, spec.get("cwd")))
    if cwd is None or not os.path.isabs(cwd) or os.path.islink(cwd):
        return None
    return {"session_id": session_id, "source": source, "cwd": cwd, "transcript_path": None, "agent": agent}


def _hook(raw: dict, named: str | None = None) -> dict | None:
    """The fields the recorder uses, each checked; None when any required one is missing or unusable.

    Claude Code's payload is read as it always was. Another agent's payload is mapped by its adapter first, then its
    id, source and cwd get the same checks. `named` (record-base --agent NAME) is the agent the hook's own config says
    it is: it replaces the guess `_which` makes from the payload's shape, and a name that is neither Claude Code nor an
    adapter's records nothing.
    """
    from .locate import valid_session_id
    from .readers import agents

    if named is not None:
        # a name the allow-list does not hold records nothing; a Claude-shaped payload (Codex and Droid send one) is
        # read as Claude Code's is, and carries the named agent
        agent = named if named in agents() else None
        claude_shaped = agent is not None and agent not in _ADAPTERS
    else:
        agent = _which(raw)
        claude_shaped = agent == CLAUDE
    if agent is None:
        return None
    if agent == "cursor" and isinstance(raw.get("workspace_roots"), list):
        raw = {**raw, "workspace_roots": [_drive_path(r) for r in raw["workspace_roots"]]}
    if claude_shaped:
        session_id, source, cwd = raw.get("session_id"), raw.get("source"), _text(raw.get("cwd"))
        if raw.get("hook_event_name") != "SessionStart" or not isinstance(session_id, str) \
                or not valid_session_id(session_id):
            return None
        if not isinstance(source, str) or not _SOURCE.fullmatch(source) or cwd is None or not os.path.isabs(cwd):
            return None
        return {"session_id": session_id, "source": source, "cwd": cwd, "transcript_path": _text(raw.get("transcript_path")),
                "agent": agent}
    hook = _vendor(raw, agent)
    if hook is None or not isinstance(hook["session_id"], str) or not valid_session_id(hook["session_id"]) \
            or not isinstance(hook["source"], str) or not _SOURCE.fullmatch(hook["source"]):
        return None
    return _in_cursor_project(raw, hook) if named == "cursor" else hook


def _drive_path(value):
    """On Windows, a folder written /c:/x (as Cursor may) as c:/x; anything else as it is."""
    return value[1:] if os.name == "nt" and isinstance(value, str) and _SLASH_DRIVE.match(value) else value


def _folder(path: str) -> str:
    """The real folder path names, in the case the filesystem compares."""
    return os.path.normcase(os.path.realpath(path))


def _in_cursor_project(raw: dict, hook: dict) -> dict | None:
    """hook for the workspace root that is CURSOR_PROJECT_DIR, the folder the hook command starts in; None, said on
    stderr, when the variable is not an absolute path to one of the roots."""
    project = _drive_path(os.environ.get("CURSOR_PROJECT_DIR", ""))
    if os.path.isabs(project):
        real = _folder(project)
        roots = raw.get("workspace_roots")
        for root in roots if isinstance(roots, list) else []:
            if _text(root) and os.path.isabs(root) and not os.path.islink(root) and _folder(root) == real:
                return {**hook, "cwd": root}
    sys.stderr.write("session-verdict: CURSOR_PROJECT_DIR is not one of Cursor's workspace_roots, so no base was "
                     "recorded\n")
    return None


def _repo_entry(cwd: Path, clock: _Clock) -> tuple[dict | None, str | None]:
    """(entry, None) for the repo of cwd, or (None, why not) when it has none or git cannot be run safely.

    Every call goes through gitrepo.git: the repo's config is read as text first and refused when a key could run a
    program, and the fixed command-line config turns off fsmonitor and hooks, so nothing from the repo runs. Each call
    gets only the time the command has left as its timeout.
    """
    from . import gitrepo
    from .gitrepo import GitError, GitTooOld, git, require_git

    def run(*args: str, check: bool = True) -> str:
        gitrepo._TIMEOUT = clock.left()  # the one seam gitrepo has for a call's timeout
        return git(cwd, *args, check=check)

    saved = gitrepo._TIMEOUT
    try:
        gitrepo._TIMEOUT = clock.left()
        require_git(cwd)
        # one rev-parse for what took five calls: a git that is slow to start then still ends inside the deadline
        lines = run("rev-parse", "--is-inside-work-tree", "--path-format=absolute", "--show-toplevel",
                    "--git-common-dir", _HEAD_COMMIT, "--abbrev-ref", "HEAD", check=False).split("\n")[:-1]
        if lines[:1] != ["true"]:
            return None, NOTE_NOT_REPO
        if lines[-1] == _HEAD_COMMIT:  # git prints back the revision it cannot resolve, and nothing after it
            return None, NOTE_NO_COMMITS
        if len(lines) < 5:
            return None, NOTE_GIT_FAILED
        top, common, head, branch = lines[1], lines[2], lines[-2], lines[-1]
        if len(lines) > 5:  # a folder name with a line break in it: the two paths are asked for one at a time
            top = run("rev-parse", "--show-toplevel").rstrip("\n")
            common = run("rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\n")
        if not _HEX40.fullmatch(head):
            return None, NOTE_GIT_FAILED
        branch = None if branch == "HEAD" else branch  # detached
        count = run("rev-list", "-g", "--count", "HEAD", check=False).strip()
        dirty = bool(run("status", "--porcelain", "--ignore-submodules=all").strip())
    except _Late:
        return None, NOTE_TIMEOUT
    except GitTooOld:
        return None, NOTE_GIT_OLD
    except GitError as exc:
        key = getattr(exc, "key", None)
        if isinstance(key, str) and _KEY.fullmatch(key):
            return None, f"{NOTE_UNSAFE} ({key})"
        return None, NOTE_TIMEOUT if "timed out" in str(exc) else NOTE_GIT_FAILED
    except (OSError, ValueError):
        return None, NOTE_GIT_FAILED
    finally:
        gitrepo._TIMEOUT = saved
    if not top or not common or not count.isdigit():
        return None, NOTE_GIT_FAILED
    return {"top": os.path.realpath(top), "git_common_dir": os.path.realpath(common), "head": head, "branch": branch,
            "reflog_count": int(count), "dirty": dirty}, None


def _now() -> str:
    """The time now as ISO 8601 UTC with a Z."""
    from .gitrepo import iso

    return iso(time.time())


def _dump(body: dict) -> bytes:
    """One ASCII JSON line, so no raw non-ASCII or control character is ever stored."""
    return (json.dumps(body, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def _base_bytes(hook: dict, repos: list[dict], note: str | None, at: str, left: int = 0) -> bytes:
    """The exact bytes of base.json, within MAX_FILE: a fixed key order, one line.

    `note` is present only when `repos` is empty, projects were `left` out or fields had to go. A record over the cap
    loses, in this order, `transcript_path`, `cwd` and `git_common_dir` (each becomes null), and the note names what
    went; if it is still over, projects go from the end and are counted, and the last one empties `repos`. A file is always written, so "too long" never reads as "the hook did not run".
    """
    repos = [dict(r) for r in repos[:MAX_REPOS]]
    fields = {"transcript_path": hook["transcript_path"], "cwd": hook["cwd"]}
    dropped: list[str] = []

    def build() -> bytes:
        parts = [note] if note and not repos else []
        if left:
            parts.append(f"{NOTE_LEFT}: {left}")
        if dropped:
            parts.append(f"{NOTE_CUT}: {', '.join(dropped)}")
        body: dict = {"schema": SCHEMA, "session_id": hook["session_id"], "source": hook["source"], "at": at,
                      "repos": repos}
        if hook.get("agent", CLAUDE) != CLAUDE:  # a Claude Code file is byte-for-byte what it always was
            body["agent"] = hook["agent"]
        if parts:
            body["note"] = "; ".join(parts)
        body["cwd"], body["transcript_path"] = fields["cwd"], fields["transcript_path"]
        return _dump(body)

    data = build()
    for name in ("transcript_path", "cwd", "git_common_dir"):
        if len(data) <= MAX_FILE:
            break
        if name == "git_common_dir":
            if not repos:
                continue
            for r in repos:
                r[name] = None
        else:
            fields[name] = None
        dropped.append(name)
        data = build()
    while len(data) > MAX_FILE and len(repos) > 1:
        repos.pop()
        left += 1
        data = build()
    if len(data) > MAX_FILE:
        left += 1 if left else 0
        repos.clear()
        dropped.append("repos")
        data = build()
    return data


def _event_bytes(hook: dict, repos: list[dict], at: str) -> bytes:
    """One line for base-events.jsonl: the later firing's source, time and head."""
    head = repos[0]["head"] if repos else None
    body = {"schema": SCHEMA, "session_id": hook["session_id"], "source": hook["source"], "at": at, "head": head}
    if hook.get("agent", CLAUDE) != CLAUDE:
        body["agent"] = hook["agent"]
    return _dump(body)


def _mine(info: os.stat_result, fd: int | None = None) -> bool:
    """Whether the user running this owns the file described by info (on Windows, the open file `fd`; when its owner
    cannot be read, it is not mine)."""
    return fsops.mine(info, fd)


def _create_once(folder: int, data: bytes) -> bool:
    """Create base.json holding all of `data`, mode 0600, only if nothing is there (a link counts); True when created."""
    return fsops.create_once(folder, BASE_NAME, data)


def _append_event(folder: int, line: bytes) -> None:
    """Append one line to base-events.jsonl, only to a plain file of the user's own with one link, within a cap.

    The open cannot block: O_NONBLOCK makes a FIFO with no reader fail at once, and a FIFO with a reader, a device, a
    folder, a file with a second hard link or someone else's file is opened and then left alone, judged by fstat.
    """
    fsops.append_capped(folder, EVENTS_NAME, line, MAX_EVENTS, owner_check=_mine)


def _guard_repo(cwd: Path, entry: dict | None) -> Path:
    """The repo the state folder must stay out of, or a folder that is no repo when cwd is in none.

    The refusal is for a state folder inside the repo that holds cwd, where its files would show up as changes. A cwd
    in no repo (a home folder, say) has none to protect, so it must not refuse the usual state folder below it.
    """
    from .cli import _repo_root

    if entry is not None:
        return Path(entry["top"])
    if os.path.lexists(_repo_root(cwd) / ".git"):
        return cwd  # git could not say, but a .git entry is there
    return Path(tempfile.gettempdir()) / "session-verdict-no-repo"


def _recorded(folder: int) -> bool:
    """Whether something is already at base.json's name."""
    try:
        fsops.stat_at(BASE_NAME, folder)
    except OSError:
        return False
    return True


def record(stream: BinaryIO, clock: _Clock, agent: str | None = None) -> None:
    """Read one SessionStart input from stream and write base.json once, or append an event; may raise."""
    raw = _read_input(stream, clock)
    hook = _hook(raw, agent) if raw is not None else None
    if hook is None:
        return
    cwd = Path(hook["cwd"])
    if not cwd.is_dir():
        return
    from .cli import _open_state, _open_state_root, _out_dir, _repo_root, _state_split, _vet_state

    entry, note = _repo_entry(cwd, clock)
    repos = [entry] if entry is not None else []
    at = _now()
    target = _out_dir(None, hook["session_id"])
    shown, parts = _state_split(target)
    root_fd = _open_state_root(shown, _guard_repo(cwd, entry))
    try:
        _vet_state(shown, parts)
        folder = _open_state(root_fd, shown, parts)
    finally:
        os.close(root_fd)
    try:
        left = 0
        # a folder in no project (a start inside one, or in its .git, is not that): its projects, at the first firing
        if note == NOTE_NOT_REPO and not os.path.lexists(_repo_root(cwd) / ".git") and not _recorded(folder):
            repos, left = start_above.projects(cwd, clock, MAX_REPOS)
        if not _create_once(folder, _base_bytes(hook, repos, note, at, left)):
            _append_event(folder, _event_bytes(hook, repos, at))
    finally:
        os.close(folder)


def agent_arg(args: list[str]) -> str | None:
    """The NAME of `--agent NAME` or `--agent=NAME` in record-base's arguments; None without it. Anything else in the
    arguments is ignored, as a hook's extra arguments always were."""
    for i, word in enumerate(args):
        if word == "--agent":
            return args[i + 1] if i + 1 < len(args) else ""
        if word.startswith("--agent="):
            return word[len("--agent="):]
    return None


def run(stream: BinaryIO | None = None, args: list[str] | None = None) -> int:
    """The record-base command: record, print nothing to stdout, and return 0 whatever happens. The one line on stderr is
    Cursor's, when its project folder and workspace roots disagree.

    With `--agent NAME` in args the recorded base carries that agent; without it the agent is told from the payload."""
    # a hook must never fail the session, and there is nowhere safe to say why, so every error is dropped
    with contextlib.suppress(BaseException):
        clock = _Clock(SECONDS)
        record(sys.stdin.buffer if stream is None else stream, clock, agent_arg(args or []))
    return 0


# ---- reading: what `check` takes from base.json -------------------------------------------------------------------

_TOP_KEYS = frozenset({"schema", "session_id", "source", "at", "repos", "note", "cwd", "transcript_path", "agent"})
_REPO_KEYS = frozenset({"top", "git_common_dir", "head", "branch", "reflog_count", "dirty"})


@dataclasses.dataclass(frozen=True)
class RecordRead:
    """What reading the session's base.json gave: no file, a refused file with the one reason, or a vetted entry.

    A vetted entry has passed the checks that need no git: the file is a plain file of the user's own with one link,
    inside the size cap, strict JSON of the fixed shape, for this session, and holding an entry for this repo's top.
    The commit is not yet known to exist or to be an ancestor of HEAD; `resolve_base` checks that.
    """

    state: str  # "absent", "refused" or "found"
    reason: str | None = None
    head: str | None = None
    source: str | None = None
    at: str | None = None
    reflog_count: int | None = None
    mtime: float | None = None
    note: str | None = None  # the hook's `note` when the record holds no entry for this repo (a refused record)
    dirty: bool | None = None  # the repo held uncommitted changes when the hook recorded the session's start
    dirty_unknown: bool = False  # the record says so itself (null): the hook did not ask
    unlisted: bool = False  # the record is sound and does not name this project


def _no(reason: str, note: str | None = None) -> RecordRead:
    """A refused record, with the one reason and, when the hook left one, its note."""
    return RecordRead("refused", reason, note=note)


def _is_folder_at(name: str, folder: int) -> bool:
    """Whether a name below the open folder is a folder itself (not a link to one); False when it cannot be looked at."""
    try:
        info = fsops.stat_at(name, folder)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not fsops.is_link(info)


def _pairs(items: list) -> dict:
    """A JSON object that repeats a key is refused, so two readers cannot disagree on it."""
    out: dict = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _step(fd: int, name: str, shown: str) -> tuple[int | None, str | None]:
    """Open the folder `name` below fd without following a link: (descriptor, None), (None, None) when it is not
    there, or (None, why) when it is a link, someone else's, or cannot be opened. Never makes anything."""
    try:
        nxt = fsops.open_dir(name, fd)
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, f"the folder {shown} is a link or cannot be opened"
    if os.name == "nt":
        theirs = not fsops.owned_by_me(nxt)
    else:
        theirs = hasattr(os, "getuid") and os.fstat(nxt).st_uid != os.getuid()
    if theirs:
        os.close(nxt)
        return None, f"the folder {shown} belongs to another user"
    return nxt, None


def _open_record(session_id: str, repo: Path) -> tuple[int | None, str | None, Path]:
    """The session's state folder opened for reading, link by link: (fd, None, shown), (None, None, shown) when no
    folder is there, or (None, why, shown). It makes nothing, and refuses a state folder inside the repo."""
    from .cli import _home_is_link, _out_dir, _refuse_inside_repo, _state_split, _vet_root

    target = _out_dir(None, session_id)
    shown, parts = _state_split(target)
    where = Path(os.path.realpath(shown.parent)) / shown.name
    if _home_is_link(shown.parent):
        return None, f"the folder {shown.parent} is a link", target
    try:
        if fsops.is_link(os.lstat(where)):
            return None, f"the folder {where} is a link", target
        fd = fsops.open_dir(where)
    except FileNotFoundError:
        return None, None, target
    except OSError:
        return None, f"the folder {where} cannot be opened", target
    try:
        _vet_root(fd, where)
        _refuse_inside_repo(where, repo)
    except Exception as exc:  # noqa: BLE001  UsageError from the writer's own vet; its text says "nothing was written"
        os.close(fd)
        return None, f"the folder {where} cannot be used: {str(exc).split(';')[0].split(' (chmod')[0]}", target
    here = where
    for part in parts:
        here = here / part
        nxt, why = _step(fd, part, str(here))
        os.close(fd)
        if nxt is None:
            return None, why, target
        fd = nxt
    return fd, None, target


def _parse(data: bytes, session_id: str) -> tuple[dict | None, str | None]:
    """(body, None) when data is a base.json of the fixed shape for this session, else (None, the one reason)."""
    from .gitrepo import epoch

    try:
        body = json.loads(data.decode("utf-8"), object_pairs_hook=lambda items: _pairs(items))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, "the file is not valid JSON"
    if not isinstance(body, dict) or not _TOP_KEYS.issuperset(body) or not {"schema", "session_id", "source", "at",
                                                                          "repos"} <= set(body):
        return None, "the file lacks the expected fields"
    if body["schema"] != SCHEMA or isinstance(body["schema"], bool):
        return None, "this version cannot read the file's format"
    if not isinstance(body["session_id"], str) or not isinstance(body["source"], str) or \
            not _SOURCE.fullmatch(body["source"]) or not isinstance(body["at"], str):
        return None, "the file has a field of the wrong type"
    try:
        epoch(body["at"])
    except (ValueError, OverflowError):
        return None, "the file's time is not a time"
    if not isinstance(body["repos"], list) or len(body["repos"]) > MAX_REPOS or \
            not all(isinstance(r, dict) and _REPO_KEYS.issuperset(r) and isinstance(r.get("top"), str) and
                    isinstance(r.get("head"), str) for r in body["repos"]) \
            or len({r["top"] for r in body["repos"]}) != len(body["repos"]):
        return None, "the file's list of projects is in the wrong form"
    if "agent" in body and (not isinstance(body["agent"], str) or not _AGENT.fullmatch(body["agent"])):
        return None, "the file has a field of the wrong type"
    if body["session_id"] != session_id:
        return None, "the file is for another session"
    return body, None


def read_record(session_id: str, top: Path, repo: Path) -> RecordRead:
    """The recorded base for this session and the repo whose top is `top`, read without changing anything.

    The state folder is opened link by link and never made; the file is opened without following a link and without
    blocking, and must be a plain file of the user's own with one link. Every value in it is data: nothing from it is
    run, evaluated or followed. A reason is a fixed text, with any value from the file scrubbed.
    """
    from .text import untrusted

    try:
        folder, why, _ = _open_record(session_id, repo)
        if folder is None:
            return _no(why) if why else RecordRead("absent")
        try:
            fd = fsops.open_nofollow(BASE_NAME, os.O_RDONLY | fsops.NONBLOCK, folder)
        except FileNotFoundError:
            return RecordRead("absent")
        except OSError:
            # Windows refuses to open a folder as a file (with the error a link gets): a folder is named as one
            if _is_folder_at(BASE_NAME, folder):
                return _no(f"{BASE_NAME} is not a plain file")
            return _no(f"{BASE_NAME} is a link or cannot be opened")
        finally:
            os.close(folder)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return _no(f"{BASE_NAME} is not a plain file")
            if info.st_nlink != 1:
                return _no(f"{BASE_NAME} has more than one link")
            if not _mine(info, fd):
                return _no(f"{BASE_NAME} belongs to another user")
            if info.st_size == 0:
                return _no(f"{BASE_NAME} is empty")
            if info.st_size > MAX_FILE:
                return _no(f"{BASE_NAME} is larger than {MAX_FILE} bytes")
            data = os.read(fd, MAX_FILE + 1)
        finally:
            os.close(fd)
    except OSError:
        return _no(f"{BASE_NAME} could not be read")
    body, why = _parse(data, session_id)
    if body is None:
        return _no(why or f"{BASE_NAME} could not be read")
    real = os.path.realpath(top)
    tops = [r["top"] for r in body["repos"]]
    entry = next((r for r in body["repos"] if r["top"] == real), None)
    if entry is None:
        seen = ", ".join(f"`{untrusted(t)[:200]}`" for t in tops[:3]) or "no repo"
        note = body.get("note")
        refused = _no(f"no starting commit was recorded for `{untrusted(real)[:200]}`; the plugin recorded {seen}",
                      untrusted(note)[:300] if isinstance(note, str) and note else None)
        return dataclasses.replace(refused, unlisted=True)
    head, count = entry["head"], entry.get("reflog_count")
    if not _HEX40.fullmatch(head):
        return _no("the recorded starting point is not a commit id")
    dirty = entry.get("dirty")
    return RecordRead("found", None, head, body["source"], body["at"],
                      count if isinstance(count, int) and not isinstance(count, bool) else None, info.st_mtime,
                      dirty=dirty if isinstance(dirty, bool) else None,
                      dirty_unknown="dirty" in entry and dirty is None)
