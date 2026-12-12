"""Read an events.jsonl that `record-event` wrote into the FileEvents that the transcript readers return.

A vendor reader for an agent whose tool hooks record its events (recorder.py) imports read() from here, so every such
agent is judged the same way. A line is one event as the hook saw it; a "pre" line and its "post" line with the same
tool_id are one call, judged by the post. A line that is not a whole record of this session is skipped and counted,
never raised on. A file that is not a plain file under the cap is refused with one gap and no events. Every event
carries the gap that the hook recorded it, not an independent reader: the agent's shell could change the file.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass

from .. import fsops, recorder
from ..claude_code import FileEvents
from ..model import Actor, Capture, Event, Gap, Kind, Source, Status
from ..records import ReadResult
from ..text import scrub

EXIT_SOURCES = ("numeric", "none")
NOT_READ = "recorded_not_read"
UNREADABLE = "recorded_lines_unreadable"
RECORDED = "recorded_by_hook"
_RECORDED_TEXT = ("These events were recorded by the agent's own hook, not read independently: the agent's shell could "
                  "change the file.")
_SCRUBBED = ("at", "tool", "tool_id", "command", "folder", "output")
_BROKEN = object()  # a line that is not JSON at all, as opposed to JSON that is not a record


class _Refused(Exception):
    """The file is not read; the message completes "The recorded events file was not read: ..."."""


@dataclass(frozen=True)
class _Who:
    """The ids and the actor every event of one read carries."""

    session_id: str
    agent_id: str
    parent_agent_id: str | None
    actor: Actor
    source_name: str


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None) -> FileEvents:
    """The events of one recorded events file; session_dir and root are accepted for the reader keywords and unused."""
    try:
        data = _bytes(os.fspath(source))
    except _Refused as exc:
        return _refused(str(exc))
    rows, unreadable, held = _lines(data, session_id)
    rows, removed = _clean_rows(rows)
    who = _Who(session_id, agent_id, parent_agent_id, actor, source_name)
    events = [event for line, row, no_result in _calls(rows) for event in _call_events(who, line, row, no_result)]
    gaps = []
    if unreadable:
        many = len(unreadable)
        gaps.append(Gap(UNREADABLE, f"{many} recorded line{'s' if many != 1 else ''} could not be read and "
                                    f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
    gaps.append(Gap(RECORDED, _RECORDED_TEXT, (), None, None))
    read_result = ReadResult(records=[], unreadable_lines=unreadable, held_last_line=held,
                             sha256=hashlib.sha256(data).hexdigest())
    return FileEvents(events=events, version=None, gaps=gaps, unknown_types={}, invisible_removed=removed,
                      read=read_result)


def _refused(reason: str) -> FileEvents:
    """No events, one gap that says why the file was not read."""
    gap = Gap(NOT_READ, f"The recorded events file was not read: {reason}.", ("every",), None, None)
    return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0,
                      read=ReadResult(records=[], unreadable_lines=[], held_last_line=False, sha256="",
                                      refused=reason))


def _bytes(path: str) -> bytes:
    """The bytes of a regular file that is no link and no larger than the recorder's cap; _Refused otherwise."""
    cap = recorder.CAP
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise _Refused(f"it could not be opened ({exc.strerror})") from exc
    if fsops.is_link(info):
        raise _Refused("it is a link")
    try:
        fd = fsops.open_nofollow(path, os.O_RDONLY | fsops.NONBLOCK)  # a FIFO with no writer cannot block the read
    except OSError as exc:
        raise _Refused(f"it could not be opened ({exc.strerror})") from exc
    try:
        opened = os.fstat(fd)  # the type is judged before any read, so a folder or a device is never read
        if not stat.S_ISREG(opened.st_mode):
            raise _Refused("it is not a regular file")
        if opened.st_size > cap:
            raise _Refused(f"it is larger than {cap} bytes")
        data = _read_capped(fd, cap)
    finally:
        os.close(fd)
    if len(data) > cap:  # the file grew while it was read
        raise _Refused(f"it is larger than {cap} bytes")
    return data


def _read_capped(fd: int, cap: int) -> bytes:
    """Up to cap + 1 bytes from fd: one byte more than the cap shows the file grew past it."""
    chunks, total = [], 0
    while total <= cap:
        chunk = os.read(fd, min(65536, cap + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _parsed(piece: bytes):
    """The JSON value of one line, or _BROKEN when it is not JSON text."""
    try:
        return json.loads(piece.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _BROKEN


def _lines(data: bytes, session_id: str) -> tuple[list[tuple[int, dict]], list[int], bool]:
    """The valid records as (line number, record), the numbers of the lines that are not, and whether the last
    unterminated line is held (it does not parse yet, so it is not counted)."""
    pieces = data.split(b"\n")
    tail = pieces.pop()  # what follows the last newline: nothing when the file ends with one
    rows: list[tuple[int, dict]] = []
    unreadable: list[int] = []
    for number, piece in enumerate(pieces, 1):
        if not piece.strip():
            continue
        value = _parsed(piece)
        if _is_row(value, session_id):
            rows.append((number, value))
        else:
            unreadable.append(number)
    held = False
    if tail.strip():
        value = _parsed(tail)
        if value is _BROKEN:
            held = True
        elif _is_row(value, session_id):
            rows.append((len(pieces) + 1, value))
        else:
            unreadable.append(len(pieces) + 1)
    return rows, unreadable, held


def _is_str(value) -> bool:
    return isinstance(value, str)


def _opt_str(value) -> bool:
    return value is None or isinstance(value, str)


def _is_int(value) -> bool:
    return type(value) is int


def _is_bool(value) -> bool:
    return type(value) is bool


def _opt_bool(value) -> bool:
    return value is None or type(value) is bool


def _is_exit(value) -> bool:
    """{"value": whole number or null, "source": numeric or none}; a number is numeric and null is none, so a
    success flag or a boolean never stands for an exit number."""
    if not isinstance(value, dict):
        return False
    number, source = value.get("value"), value.get("source")
    return (number is None and source == "none") or (_is_int(number) and source == "numeric")


def _is_row(value, session_id: str) -> bool:
    """Whether value is one recorder line of this session, with every field of its type."""
    if not isinstance(value, dict):
        return False
    edited = value.get("edited")
    return (type(value.get("schema")) is int and value["schema"] == recorder.SCHEMA
            and value.get("session_id") == session_id and value.get("event") in recorder.EVENT_KINDS
            and _is_str(value.get("agent")) and _is_int(value.get("n")) and _is_str(value.get("at"))
            and _opt_str(value.get("tool")) and _opt_str(value.get("tool_id"))
            and _opt_str(value.get("command")) and _opt_str(value.get("folder"))
            and _is_exit(value.get("exit")) and _opt_bool(value.get("failed"))
            and isinstance(edited, list) and all(_is_str(path) for path in edited)
            and _opt_str(value.get("output")) and _is_bool(value.get("output_cut"))
            and _is_str(value.get("label")))


def _clean_rows(rows: list[tuple[int, dict]]) -> tuple[list[tuple[int, dict]], int]:
    """The rows with invisible characters dropped from their text, as the Claude Code reader drops them, and the
    number dropped."""
    removed = 0
    cleaned = []
    for number, row in rows:
        out = dict(row)
        for key in _SCRUBBED:
            if isinstance(out.get(key), str):
                out[key], dropped = scrub(out[key])
                removed += dropped
        paths = []
        for path in out["edited"]:
            text, dropped = scrub(path)
            paths.append(text)
            removed += dropped
        out["edited"] = paths
        cleaned.append((number, out))
    return cleaned, removed


def _result_follows(rows: list[tuple[int, dict]], index: int) -> bool:
    """Whether the row after rows[index] is a result line for the same non-null command."""
    if index + 1 >= len(rows):
        return False
    _, nxt = rows[index + 1]
    command = rows[index][1]["command"]
    return nxt["event"] != "pre" and command is not None and nxt["command"] == command


def _calls(rows: list[tuple[int, dict]]) -> list[tuple[int, dict, bool]]:
    """The calls in file order as (line, the line that judges it, whether it has no result).

    A pre and a post with the same non-null tool_id are one call, judged by the post. A pre that never meets its post
    is a call with no result. A pre with a null tool_id is never paired by id: it is absorbed by the post directly
    after it with the same command, and is a call with no result otherwise. A post with no pre is a call on its own.
    """
    calls: list[tuple[int, dict, bool]] = []
    waiting: dict[str, tuple[int, dict]] = {}
    for index, (line, row) in enumerate(rows):
        tool_id = row["tool_id"]
        if row["event"] == "pre":
            if tool_id is None:
                if not _result_follows(rows, index):
                    calls.append((line, row, True))
            else:
                if tool_id in waiting:
                    calls.append((*waiting[tool_id], True))
                waiting[tool_id] = (line, row)
        elif tool_id is not None and tool_id in waiting:
            del waiting[tool_id]
            calls.append((line, row, False))
        else:
            calls.append((line, row, False))
    calls.extend((line, row, True) for line, row in waiting.values())
    return sorted(calls, key=lambda call: call[0])


def _status(row: dict, no_result: bool) -> Status:
    """The call's status: an unpaired pre has no result; an exit number decides when there is one, else the failed
    flag; with neither, the outcome is not known."""
    if no_result:
        return Status.NO_RESULT
    number = row["exit"]["value"]
    if number is not None:
        return Status.COMPLETED if number == 0 else Status.FAILED
    if row["failed"] is True:
        return Status.FAILED
    if row["failed"] is False:
        return Status.COMPLETED
    return Status.NO_RESULT


def _call_events(who: _Who, line: int, row: dict, no_result: bool) -> list[Event]:
    """The events of one call: a SHELL event with a command, one EDIT event per edited path without one, else a TOOL
    event."""
    status = _status(row, no_result)
    if row["command"] is not None:
        detail = {"command": row["command"], "cwd": row["folder"], "exit_code": row["exit"]["value"],
                  "output": row["output"] or "", "background": False, "background_task_id": None,
                  "persisted_path": None, "full_output_available": False, "exit_evidence": row["exit"]["source"],
                  "recorded_by_hook": True}
        if row["edited"]:
            detail["edited"] = list(row["edited"])
        return [_event(who, line, row, Kind.SHELL, detail, status)]
    if row["edited"]:
        return [_event(who, line, row, Kind.EDIT, _edit_detail(row, path), status) for path in row["edited"]]
    detail = {"tool": row["tool"], "output": row["output"] or "", "recorded_by_hook": True}
    return [_event(who, line, row, Kind.TOOL, detail, status)]


def _edit_detail(row: dict, path: str) -> dict:
    """EDIT detail with the keys the Claude Code reader gives an edit; the recorder has no old or new text."""
    return {"path": path, "tool": row["tool"] or "", "old": None, "new": None, "create": False, "hunks": None,
            "replace_all": False, "old_starts": [], "new_starts": [], "recorded_by_hook": True}


def _event(who: _Who, line: int, row: dict, kind: Kind, detail: dict, status: Status) -> Event:
    """One event at the line that judges the call; seq is numbered later by the timeline."""
    capture = Capture.TRUNCATED if row["output_cut"] else Capture.FULL
    return Event(-1, row["at"], kind, who.session_id, who.agent_id, who.parent_agent_id, who.actor,
                 Source(who.source_name, line), status, capture, row["tool_id"], row["tool"] or "", detail)
