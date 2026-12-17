"""Read one Cursor agent transcript, and the terminal logs beside it, into the FileEvents the readers return.

A transcript line holds `text` and `tool_use` items and never a `tool_result`, so Cursor keeps a call, not its output.
A Shell call's exit status is known only from a terminal log in the project's `terminals` folder whose header command
is the same text, and whose trailer names an exit code. Where no log, or more than one candidate, matches, the exit
status stays "unknown" (exit_code None, status no_result): it is never assumed to be 0.

A match is made within the one transcript read, so a terminal log that a call in another session also names is not
checked across sessions: the reader cannot see those. Nothing calls this module yet; the reader seam (readers.py) and
its allow-list (data/agents.json) are unchanged.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .model import Actor, Capture, Event, Gap, Kind, Source, Status
from .readers import FileEvents
from .records import read_jsonl
from .text import redact, scrub

_DATA = Path(__file__).with_name("data")
_TOOLS = json.loads((_DATA / "cursor_tools.json").read_text(encoding="utf-8"))
_GROUP_KIND = {"shell": Kind.SHELL, "read": Kind.READ, "edit": Kind.EDIT}
_TOOL_KIND = {name: _GROUP_KIND[group] for group, names in _TOOLS.items() if group in _GROUP_KIND for name in names}

NO_RESULTS = "cursor_no_tool_results"
NO_TERMINALS = "cursor_no_terminals"
UNREADABLE = "cursor_lines_unreadable"
MALFORMED = "cursor_records_malformed"
TERMINAL_UNREADABLE = "cursor_terminal_unreadable"
REFUSED = "cursor_transcript_not_read"

_SUCCEEDED = frozenset({"succeeded", "success"})  # only the first is seen in a real log
_TERMINAL_HEAD = 8192  # a terminal log is never read whole: its header is at the top and its trailer at the end
_TERMINAL_TAIL = 8192
_CUT = 2000
# the trailer Cursor writes when a command ends is the last thing in its log, so a block of that shape anywhere
# earlier is the command's own output; a code has at most nine digits
_TRAILER = re.compile(r"^---\nexit_code: (-?[0-9]{1,9})\nelapsed_ms: [0-9]{1,15}\nended_at: [^\n]*\n---[ \t]*\n*\Z",
                      re.MULTILINE)


@dataclass(frozen=True)
class _Terminal:
    """One terminal log: its file name, the command its header names, and its exit code when the trailer has one."""

    name: str
    command: str | None
    exit_code: int | None


def read_transcript(path, *, session_id: str | None = None, agent_id: str = "main",
                    parent_agent_id: str | None = None, actor: Actor = Actor.MAIN, source_name: str | None = None,
                    session_dir=None, root=None, terminals="auto") -> FileEvents:
    """The events of one Cursor transcript; terminals is the terminals folder, None for none, or "auto" to find it.

    "auto" takes <project>/terminals for a transcript at <project>/agent-transcripts/<id>/<id>.jsonl. session_dir is
    accepted for the reader keywords and unused.
    """
    path = Path(path)
    sid = session_id or path.stem
    name = source_name or f"{sid}.jsonl"
    read = read_jsonl(path, root=root)
    if read.refused is not None:
        gap = Gap(REFUSED, f"The Cursor transcript was not read: {read.refused}.", ("every",), None, None)
        return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0, read=read)
    folder = _terminals_folder(path) if terminals == "auto" else (Path(terminals) if terminals is not None else None)
    logs, unreadable_logs = _terminal_logs(folder)
    shell_commands = _shell_commands(read.records)
    matches = _match(shell_commands, logs)
    reader = _Reader(sid, agent_id, parent_agent_id, actor, name, matches)
    events = []
    for record in read.records:
        events.extend(reader.record(record))
    gaps = [Gap(NO_RESULTS, "Cursor transcripts keep each call but not its output or exit status. A Shell exit code "
                            "is known only from a terminal log whose header names the same command.", ("every",),
                        None, None)]
    if (folder is None or not folder.is_dir()) and shell_commands:
        gaps.append(Gap(NO_TERMINALS, "No terminals folder was found beside this transcript, so no Shell exit "
                                      "code is known.", ("every",), None, None))
    if unreadable_logs:
        many = unreadable_logs
        gaps.append(Gap(TERMINAL_UNREADABLE, f"{many} terminal log{'s' if many != 1 else ''} could not be read and "
                                             f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
    if read.unreadable_lines:
        many = len(read.unreadable_lines)
        gaps.append(Gap(UNREADABLE, f"{many} transcript line{'s' if many != 1 else ''} could not be read as JSON and "
                                    f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
    if reader.malformed:
        many = reader.malformed
        gaps.append(Gap(MALFORMED, f"{many} transcript line{'s' if many != 1 else ''} parsed as JSON but "
                                   f"{'is' if many == 1 else 'are'} not a Cursor record; "
                                   f"{'it was' if many == 1 else 'they were'} not used.", ("every",), None, None))
    return FileEvents(events=events, version=None, gaps=gaps, unknown_types=dict(reader.unknown),
                      invisible_removed=reader.removed, read=read)


def _terminals_folder(path: Path) -> Path | None:
    """<project>/terminals for <project>/agent-transcripts/<id>/<id>.jsonl; None for any other layout."""
    if len(path.parents) < 3 or path.parents[1].name != "agent-transcripts":
        return None
    return path.parents[2] / "terminals"


def _terminal_logs(folder: Path | None) -> tuple[list[_Terminal], int]:
    """Every regular .txt log in the folder that has a readable header, and how many could not be read."""
    if folder is None or not folder.is_dir():
        return [], 0
    logs, unreadable = [], 0
    for entry in sorted(os.scandir(folder), key=lambda e: e.name):
        if not entry.name.endswith(".txt"):
            continue
        if not entry.is_file(follow_symlinks=False):
            unreadable += 1
            continue
        log = _terminal(Path(entry.path), entry.name)
        if log is None:
            unreadable += 1
        else:
            logs.append(log)
    return logs, unreadable


def _text(raw: bytes) -> str:
    """Decode a log slice with CRLF (Windows) and lone CR line endings read as LF."""
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _terminal(path: Path, name: str) -> _Terminal | None:
    """The header command and trailer exit code of one log, reading only its head and tail; None if no header."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(_TERMINAL_HEAD)
            tail = b""
            if size > _TERMINAL_HEAD:
                f.seek(max(size - _TERMINAL_TAIL, _TERMINAL_HEAD))
                tail = f.read(_TERMINAL_TAIL)
    except OSError:
        return None
    lines = _text(head).split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    header = {}
    closed = False
    for line in lines[1:]:
        if line.strip() == "---":
            closed = True
            break
        key, sep, value = line.partition(":")
        if sep:
            header[key.strip()] = value.strip()
    if not closed:
        return None
    command = header.get("command")
    if command is not None and command.startswith('"'):
        try:
            command = json.loads(command)
        except ValueError:
            command = None
    exit_code = None
    trailer = _TRAILER.search(_text(tail or head))
    # the header says "running" until the command ends, and then how it ended. Exit 0 is taken only under a status that
    # says it succeeded, so a block printed as output cannot make a failed or killed command look like a pass. A
    # non-zero code is taken under any finished status (anything but running or none): a forged one can only lower the
    # verdict. The only real log seen says `succeeded`; the word Cursor writes for a failure is unmeasured, so none is
    # listed for it.
    if trailer:
        status = header.get("status", "").strip().lower()
        code = int(trailer.group(1))
        if status not in ("", "running") and (code != 0 or status in _SUCCEEDED):
            exit_code = code
    return _Terminal(name, command if isinstance(command, str) else None, exit_code)


def _shell_commands(records) -> list[str]:
    """The command text of every Shell call in the transcript, in order."""
    found = []
    for record in records:
        for item in _items(record.data):
            if item.get("type") == "tool_use" and item.get("name") == "Shell":
                command = (item.get("input") or {}).get("command") if isinstance(item.get("input"), dict) else None
                found.append(command if isinstance(command, str) else "")
    return found


def _match(commands: list[str], logs: list[_Terminal]) -> dict[str, tuple[str, _Terminal | None]]:
    """For each distinct command text: ("matched", log) or (reason, None). Only one clear pairing is ever used."""
    by_command: dict[str, list[_Terminal]] = defaultdict(list)
    for log in logs:
        if log.command is not None:
            by_command[log.command].append(log)
    uses = Counter(commands)
    result = {}
    for command in uses:
        candidates = by_command.get(command, [])
        if not candidates:
            result[command] = ("no_terminal", None)
        elif len(candidates) > 1:
            result[command] = ("ambiguous_terminal", None)
        elif candidates[0].exit_code is None:
            result[command] = ("unfinished_terminal", None)
        elif uses[command] > 1:
            result[command] = ("ambiguous_call", None)
        else:
            result[command] = ("matched", candidates[0])
    return result


def _items(data: dict):
    """The message items of one record, dicts only."""
    message = data.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [item for item in content if isinstance(item, dict)]


class _Reader:
    """State for one pass over one transcript's records."""

    def __init__(self, session_id, agent_id, parent_agent_id, actor, source_name, matches):
        """Hold the ids every event carries and the terminal matches for Shell commands."""
        self.session_id = session_id
        self.agent_id = agent_id
        self.parent_agent_id = parent_agent_id
        self.actor = actor
        self.source_name = source_name
        self.matches = matches
        self.unknown: Counter[str] = Counter()
        self.malformed = 0
        self.removed = 0

    def record(self, record) -> list[Event]:
        """The events one record yields; a record of no known shape is counted as malformed."""
        data = record.data
        if "role" not in data and isinstance(data.get("type"), str):
            if data["type"] != "turn_ended":
                self.unknown[f"type:{self._clean(data['type'])}"] += 1
                return []
            return [self._event(record, Kind.MARKER, {"subtype": "turn_ended", "status": self._text(data.get("status")),
                                                      "error": self._text(data.get("error"))}, name="turn_ended")]
        role = data.get("role")
        message = data.get("message")
        if not isinstance(role, str) or not isinstance(message, dict) or not isinstance(message.get("content"), list):
            self.malformed += 1
            return []
        events = []
        for item in _items(data):
            events.extend(self._item(record, role, item))
        return events

    def _item(self, record, role: str, item: dict) -> list[Event]:
        """The event for one message item: text, or a tool call by its kind; any other item is counted."""
        kind = item.get("type")
        if kind == "text" and isinstance(item.get("text"), str):
            if role == "user":
                return [self._event(record, Kind.HUMAN, {"text": self._text(item["text"]), "typed": True})]
            return [self._event(record, Kind.TEXT, {"text": self._text(item["text"])})]
        if kind == "tool_use":
            return [self._call(record, item)]
        self.unknown[f"item:{self._clean(str(kind))}"] += 1
        return []

    def _call(self, record, item: dict) -> Event:
        """One tool call: a Shell call with its matched exit status, a read, an edit, or a kept unknown tool."""
        name = item.get("name") if isinstance(item.get("name"), str) else ""
        tool_input = item.get("input") if isinstance(item.get("input"), dict) else {}
        kind = _TOOL_KIND.get(name)
        if kind is Kind.SHELL:
            return self._shell(record, name, tool_input)
        if kind is Kind.READ:
            path = _first(tool_input, ("path", "file_path", "pattern", "glob_pattern", "target_directory"))
            return self._event(record, Kind.READ, {"path_or_pattern": path}, status=Status.NO_RESULT, name=name)
        if kind is Kind.EDIT:
            path = _first(tool_input, ("path", "file_path"))
            return self._event(record, Kind.EDIT, {"path": path, "tool": name}, status=Status.NO_RESULT, name=name)
        self.unknown[f"tool:{self._clean(name) or '(unnamed)'}"] += 1
        keys = sorted(self._clean(str(k))[:200] for k in tool_input)
        return self._event(record, Kind.TOOL, {"input_keys": keys}, status=Status.NO_RESULT, name=name)

    def _shell(self, record, name: str, tool_input: dict) -> Event:
        """A Shell call: its command, and the exit status only where one terminal log matches it."""
        command = tool_input.get("command") if isinstance(tool_input.get("command"), str) else ""
        reason, log = self.matches.get(command, ("no_terminal", None))
        exit_code = log.exit_code if reason == "matched" else None
        status = Status.NO_RESULT
        if exit_code is not None:
            status = Status.COMPLETED if exit_code == 0 else Status.FAILED
        detail = {"command": self._text(command), "cwd": None, "exit_code": exit_code,
                  "exit_evidence": "derived" if exit_code is not None else "none",
                  "unmatched_reason": None if exit_code is not None else reason,
                  "terminal_log": log.name if log is not None else None,
                  "output": "", "background": False, "background_task_id": None, "persisted_path": None,
                  "full_output_available": False}
        return self._event(record, Kind.SHELL, detail, status=status, name=name)

    def _text(self, value) -> str:
        """A string kept as data: invisible characters dropped (counted), secrets redacted, cut to a head and a tail."""
        if value is None:
            return ""
        text = self._clean(str(value))
        text = redact(text)
        if len(text) > 2 * _CUT:
            return text[:_CUT] + "\n...\n" + text[-_CUT:]
        return text

    def _clean(self, value: str) -> str:
        """The string with invisible characters removed, the number removed added to the count."""
        text, removed = scrub(value)
        self.removed += removed
        return text

    def _event(self, record, kind: Kind, detail: dict, *, status: Status = Status.COMPLETED, name: str = "") -> Event:
        """One event at this record; there is no tool-use id or timestamp in the Cursor transcript."""
        return Event(-1, "", kind, self.session_id, self.agent_id, self.parent_agent_id, self.actor,
                     Source(self.source_name, record.line), status, Capture.FULL, None, self._clean(name), detail)


def _first(tool_input: dict, keys) -> str:
    """The first string among the named input keys, or ''."""
    for key in keys:
        value = tool_input.get(key)
        if isinstance(value, str):
            return redact(value[:_CUT])
    return ""
