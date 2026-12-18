"""Find a session's transcript by id, list candidate sessions by content, and find its subagent files."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import gitrepo, records
from .records import Refused, read_jsonl, read_small

_HEAD_BYTES = records.LIMITS["list_head_bytes"]
_HEAD_RECORDS = records.LIMITS["list_head_records"]

_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")
_BOM = "\ufeff"


class LocateError(Exception):
    """The session could not be found: an invalid id, no match, or more than one match."""

    def __init__(self, message: str):
        """Keep the message for the caller to print."""
        super().__init__(message)
        self.message = message


class NoSession(LocateError):
    """No session was read: it was not found, is ambiguous, or is a file that must not be trusted."""


@dataclass(frozen=True)
class Candidate:
    """A session whose records name this folder as their cwd."""

    session_id: str
    cwd: str
    first_timestamp: str
    first_prompt: str
    continues: tuple[str, ...] = ()


def config_dir(explicit: str | None) -> Path:
    """The Claude Code config folder: explicit, else $CLAUDE_CONFIG_DIR, else ~/.claude."""
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".claude"


def valid_session_id(value: str) -> bool:
    """True for an id that is safe to use as one path component."""
    return isinstance(value, str) and _SESSION_ID.fullmatch(value) is not None


def find_session(config: Path, session_id: str) -> Path:
    """The one main transcript <config>/projects/*/<id>.jsonl; the id is checked before any filesystem use."""
    if not valid_session_id(session_id):
        raise LocateError(f"not a valid session id: {session_id!r}")
    projects = Path(config) / "projects"
    matches = sorted(p for p in projects.glob(f"*/{session_id}.jsonl") if p.is_file())
    if not matches:
        raise NoSession(f"no session {session_id} under {projects}")
    if len(matches) > 1:
        listed = ", ".join(str(p) for p in matches)
        raise NoSession(f"more than one transcript for session {session_id}: {listed}")
    found = matches[0]
    if not records.inside(os.path.realpath(found), os.path.realpath(found.parent)):
        raise NoSession(f"the transcript for session {session_id} is a link that leads outside its folder: {found}")
    return found


def find_session_or_file(config: Path, value: str, forbidden: tuple[str, ...]) -> Path:
    """The transcript --session names: a path when it ends in .jsonl, else a session id looked up under config."""
    if isinstance(value, str) and value.endswith(".jsonl"):
        return find_transcript(value, forbidden)
    return find_session(config, value)


def find_transcript(value: str, forbidden: tuple[str, ...]) -> Path:
    """A transcript file given by path, named <session id>.jsonl; never one inside or linked into a forbidden folder.

    The file is only located here: it is read later through the same bounded reader as any transcript, and links
    in it may not leave its folder.
    """
    if "\0" in value:
        raise LocateError(f"not a valid session id: {value!r}")
    path = Path(os.path.abspath(os.path.expanduser(value)))
    if not valid_session_id(path.stem):
        raise LocateError(f"not a valid session id: {value!r} (a transcript file is named <session id>.jsonl)")
    if not os.path.lexists(path):
        raise NoSession(f"no transcript file at {path}")
    real = os.path.realpath(path)
    for root in forbidden:
        if records.inside(str(path), root) or records.inside(real, os.path.realpath(root)):
            raise NoSession(f"the transcript file {path} is inside the repo, where the agent could have written it")
    if os.path.islink(path) and not records.inside(real, os.path.realpath(path.parent)):
        raise NoSession(f"the transcript file {path} is a link that leads outside its folder")
    if not os.path.isfile(real):
        raise NoSession(f"the transcript {path} is not a regular file")
    return path


def list_candidates(config: Path, repo: Path) -> list[Candidate]:
    """Sessions whose records carry this repo, or a worktree of it, as a cwd, sorted by (first_timestamp, session_id)."""
    targets = {os.path.normpath(os.path.abspath(repo)), str(Path(repo).resolve())}
    targets.update(_worktree_targets(repo))
    found = []
    for path in sorted((Path(config) / "projects").glob("*/*.jsonl")):
        if path.is_file():
            candidate = _candidate(path, targets)
            if candidate is not None:
                found.append(candidate)
    return sorted(found, key=lambda c: (c.first_timestamp, c.session_id))


def latest_candidate(config: Path, repo: Path) -> tuple[Candidate, int] | None:
    """The session of repo whose transcript was written last, and how many sessions the repo has; None with none.

    "Last" is the transcript file's modification time, so a session resumed today beats one started later but left
    alone. Ties go to the later start, then the id. A transcript whose time cannot be read ranks oldest.
    """
    found = list_candidates(config, repo)
    if not found:
        return None

    def written(c: Candidate) -> tuple[float, str, str]:
        try:
            when = os.stat(find_session(config, c.session_id)).st_mtime
        except (OSError, LocateError):
            when = 0.0
        return (when, c.first_timestamp, c.session_id)

    return max(found, key=written), len(found)


def _worktree_targets(repo: Path) -> set[str]:
    """The work trees of the repo, as gitrepo lists them (the main one and each linked one); empty when git data is unreadable."""
    try:
        return set(gitrepo._roots(Path(repo)))
    except (OSError, ValueError):
        return set()


def _candidate(path: Path, targets: set[str]) -> Candidate | None:
    """A Candidate when a record's cwd is one of targets and the file is named <valid session id>.jsonl.

    Only the start of the file is read (the first list_head_records records or list_head_bytes bytes, whichever comes
    first), so listing a long history costs what its sessions' openings cost, not their whole size. The id is the
    file's stem, the one find_session looks up. Other valid ids the records carry (history copied in by a resumed or
    continued session) are kept in `continues`. A session that first entered this folder after its opening is not
    listed; naming it with --session still works.
    """
    session_id = path.stem
    if not valid_session_id(session_id):
        return None
    first_cwd = first_timestamp = first_prompt = None
    earlier: list[str] = []
    matched = False
    head = read_jsonl(path, root=Path(path).parent.parent, max_records=_HEAD_RECORDS, head_bytes=_HEAD_BYTES)
    for record in head.records:
        data = record.data
        cwd = data.get("cwd")
        if isinstance(cwd, str):
            first_cwd = first_cwd if first_cwd is not None else cwd
            matched = matched or os.path.normpath(cwd) in targets or (
                os.path.isabs(cwd) and "\x00" not in cwd and os.path.realpath(cwd) in targets)
        other = data.get("sessionId")
        if isinstance(other, str) and other != session_id and other not in earlier and valid_session_id(other):
            earlier.append(other)
        if first_timestamp is None and isinstance(data.get("timestamp"), str):
            first_timestamp = data["timestamp"]
        if first_prompt is None:
            first_prompt = _human_text(data)
    if not matched:
        return None
    return Candidate(session_id, first_cwd, first_timestamp or "", first_prompt or "", tuple(earlier[:5]))


def earlier_session_ids(path: Path) -> tuple[str, ...]:
    """The other valid session ids a transcript's records carry (history copied in by a resume, clear or fork).

    Empty when the file's stem is not a session id, so a transcript copied under another name is not called reopened.
    """
    session_id = Path(path).stem
    if not valid_session_id(session_id):
        return ()
    earlier: list[str] = []
    for record in read_jsonl(path, root=Path(path).parent.parent).records:
        other = record.data.get("sessionId")
        if isinstance(other, str) and other != session_id and other not in earlier and valid_session_id(other):
            earlier.append(other)
    return tuple(earlier[:5])


def _human_text(data: dict) -> str | None:
    """The text of a human-typed user record, or None."""
    origin = data.get("origin")
    human = isinstance(origin, dict) and origin.get("kind") == "human"
    if data.get("type") != "user" or not (human or data.get("turnOrigin") == "human"):
        return None
    message = data.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(t for t in texts if isinstance(t, str))
    return None


def subagent_files(session_file: Path) -> list[Path]:
    """Subagent transcripts beside a session, workflow agents one level down; never journal.jsonl."""
    folder = Path(session_file).with_suffix("") / "subagents"
    paths = [*folder.glob("agent-*.jsonl"), *folder.glob("workflows/*/agent-*.jsonl")]
    # a FIFO, device or dangling link stays in the list: reading it is refused and said so
    return sorted(p for p in paths if not p.is_dir())


def read_meta(agent_file: Path, root: Path | None = None) -> dict | None:
    """The agent-<id>.meta.json beside a subagent file, or None when missing, unreadable or not a small plain file."""
    agent_file = Path(agent_file)
    meta = agent_file.with_name(agent_file.name[: -len(".jsonl")] + ".meta.json")
    try:
        text = read_small(meta, root, records.MAX_META_BYTES).decode("utf-8", "replace")
    except Refused:
        return None
    if text.startswith(_BOM):
        text = text[1:]
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None
