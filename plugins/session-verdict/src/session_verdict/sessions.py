"""Past sessions of every agent whose transcript place a reader already knows, for `list`, `check --last` and `check --pick`.

Claude Code's sessions come from locate.py. The others are read from the places the readers' own notes name:
Kimi Code `<share dir>/sessions/<md5 of the work folder>/<id>/context.jsonl`, Cursor
`<home>/.cursor/projects/<project>/agent-transcripts/<id>/<id>.jsonl` and Gemini CLI
the `chats` folder of a project under the `tmp` folder of `<home>/.gemini`. A row says what the transcript itself says: a start time only
when a record carries one (Cursor's carry none), a folder only when it can be matched to the repo. A session that
cannot be matched to the repo is not listed. Nothing here judges anything.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .locate import list_candidates, valid_session_id
from .records import read_jsonl

CLAUDE = "claude_code"
_HEAD = 40  # records read from the start of a transcript
_HEAD_BYTES = 262_144


@dataclass(frozen=True)
class Row:
    """One past session: where to read it, when it started (None when no record says), and its first prompt line."""

    agent: str
    session_id: str
    source: Path | None  # the file or folder `check --agent` reads; None for Claude Code, found by its id
    started: str | None
    folder: str
    prompt: str
    written: float  # the transcript's last modification time, for "last"


def discover(repo: Path, config: Path, home: Path | None = None, env=None) -> list[Row]:
    """Every listed session for repo, oldest first (a row with no start time sorts by its file time)."""
    env = os.environ if env is None else env
    home = Path(home) if home is not None else Path(os.path.expanduser("~"))
    rows = _claude(repo, config) + _kimi(repo, home, env) + _cursor(repo, home) + _gemini(repo, home)
    return sorted(rows, key=lambda r: (r.started or "", r.written, r.session_id))


def _claude(repo: Path, config: Path) -> list[Row]:
    rows = []
    for c in list_candidates(config, repo):
        written = _mtime(next(Path(config, "projects").glob(f"*/{c.session_id}.jsonl"), None))
        rows.append(Row(CLAUDE, c.session_id, None, c.first_timestamp or None, c.cwd or "", c.first_prompt,
                        written))
    return rows


def _spellings(repo: Path) -> list[str]:
    """The ways the repo's path may be written: as given and with links resolved."""
    return list(dict.fromkeys((str(repo), os.path.abspath(repo), os.path.realpath(repo))))


def _kimi(repo: Path, home: Path, env) -> list[Row]:
    share = Path(env.get("KIMI_SHARE_DIR") or home / ".kimi")
    rows = []
    for spelling in _spellings(repo):
        folder = share / "sessions" / hashlib.md5(spelling.encode("utf-8"), usedforsecurity=False).hexdigest()
        for context in sorted(folder.glob("*/context.jsonl")):
            if context.is_file() and not context.is_symlink() and valid_session_id(context.parent.name):
                rows.append(Row("kimi_code", context.parent.name, context, _kimi_start(context), spelling,
                                _first_user(context, "role", "content"), _mtime(context)))
    return list({r.source: r for r in rows}.values())


def _kimi_start(context: Path) -> str | None:
    """The first wire record's time (epoch seconds) as ISO text, or None."""
    for record in _head(context.with_name("wire.jsonl")):
        stamp = record.get("timestamp")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            from .gitrepo import iso

            return iso(float(stamp))
    return None


def _cursor(repo: Path, home: Path) -> list[Row]:
    slugs = {re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower() for s in _spellings(repo)}
    rows = []
    for project in sorted((home / ".cursor" / "projects").glob("*")):
        if project.name.lower() not in slugs:
            continue
        for path in sorted(project.glob("agent-transcripts/*/*.jsonl")):
            if path.is_file() and not path.is_symlink() and path.stem == path.parent.name:
                rows.append(Row("cursor", path.stem, path, cursor_start(path), str(repo), _first_user(path, "role", "message"),
                                _mtime(path)))
    return rows


def _gemini(repo: Path, home: Path) -> list[Row]:
    wanted = {hashlib.sha256(s.encode("utf-8")).hexdigest() for s in _spellings(repo)}
    rows = []
    for path in sorted((home / ".gemini" / "tmp").glob("*/chats/session-*.jsonl")):
        if not path.is_file() or path.is_symlink():
            continue
        head = _head(path)
        meta = next((r for r in head if isinstance(r.get("sessionId"), str) and "projectHash" in r), None)
        if meta is None or meta.get("projectHash") not in wanted:
            continue
        start = meta.get("startTime")
        prompt = next((_text(r.get("content")) for r in head if r.get("type") == "user"), "")
        rows.append(Row("gemini_cli", path.stem, path, start if isinstance(start, str) else None, str(repo), prompt,
                        _mtime(path)))
    return rows


_CURSOR_TAG = re.compile(r"<timestamp>[A-Za-z]+, ([A-Za-z]{3}) (\d{1,2}), (\d{4}), (\d{1,2}):(\d{2}) ([AP]M) "
                         r"\(UTC([+-])(\d{1,2})(?::(\d{2}))?\)</timestamp>")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def cursor_start(path: Path) -> str | None:
    """A Cursor session's start, to the minute and in UTC, from the `<timestamp>` tag Cursor puts in its first user
    message ("Sunday, Nov 29, 2026, 9:24 PM (UTC-5)"). None when there is no tag or it names no offset (Cursor writes
    "UTC offset removed" in some exports): a local time with no offset is not a time."""
    from datetime import datetime, timedelta, timezone

    for record in _head(path):
        body = record.get("message")
        text = _all_text(body.get("content") if isinstance(body, dict) else None) if record.get("role") == "user" else ""
        found = _CURSOR_TAG.search(text)
        if found is None:
            continue
        month, day, year, hour, minute, half, sign, hours, mins = found.groups()
        try:
            local = datetime(int(year), _MONTHS.index(month) + 1, int(day), int(hour) % 12 + 12 * (half == "PM"),
                             int(minute))
        except ValueError:
            return None
        offset = timedelta(hours=int(hours), minutes=int(mins or 0)) * (1 if sign == "+" else -1)
        return (local - offset).replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:00Z")
    return None


def _all_text(content) -> str:
    """Every text part of a message's content, joined."""
    if isinstance(content, str):
        return content
    return "\n".join(p["text"] for p in content if isinstance(p, dict) and isinstance(p.get("text"), str)) \
        if isinstance(content, list) else ""


def _head(path: Path) -> list[dict]:
    try:
        read = read_jsonl(path, root=path.parent, max_records=_HEAD, head_bytes=_HEAD_BYTES)
    except (OSError, ValueError):
        return []
    return [r.data for r in read.records if isinstance(r.data, dict)]


def _first_user(path: Path, role_key: str, body_key: str) -> str:
    """The first line of the first user message in a transcript's head: its text, whatever shape the content has."""
    for record in _head(path):
        if record.get(role_key) == "user":
            body = record.get(body_key)
            return _text(body.get("content") if isinstance(body, dict) else body)
    return ""


def _text(value) -> str:
    """The first line of the text in a message's content: a string, or the first text part of a list."""
    if isinstance(value, list):
        value = next((p.get("text") if isinstance(p, dict) else p for p in value
                      if isinstance(p, str) or isinstance(p, dict) and isinstance(p.get("text"), str)), "")
    if not isinstance(value, str):
        return ""
    # Cursor wraps the person's words in <user_query> and puts a <timestamp> tag before them
    value = re.sub(r"<timestamp>.*?</timestamp>|</?user_query>", "", value, flags=re.DOTALL)
    return next((line.strip() for line in value.splitlines() if line.strip()), "")


def _mtime(path: Path | None) -> float:
    try:
        return os.stat(path).st_mtime if path is not None else 0.0
    except OSError:
        return 0.0


def last(rows: list[Row]) -> Row | None:
    """The row whose transcript was written last; ties go to the later start, then the id."""
    return max(rows, key=lambda r: (r.written, r.started or "", r.session_id), default=None)
