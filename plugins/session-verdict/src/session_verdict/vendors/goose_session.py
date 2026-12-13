"""Reader of a Goose session: the messages of one session in Goose's sessions.db, as the events a Claude Code
transcript gives.

built from vendor source block/goose@b87aff279222ebf269f228651120043023c749bf, read 2026-12-13; not witnessed

No real Goose session was seen, so the shapes below are the source's, not a capture. The source files read are
crates/goose/src/session/session_manager.rs (the sessions and messages tables, schema version 18),
crates/goose/src/agents/platform_extensions/developer/{shell,edit,mod}.rs (the tools and what the shell returns) and
crates/oi-kit-provider-types/src/conversation/ (how a message and its tool calls are stored). The key name
structuredContent is the MCP result field; the crate that defines the result type (rmcp) was not read.

Where it is: <data dir>/sessions/sessions.db, a SQLite file (data dir is $GOOSE_PATH_ROOT/data, else the platform's
application data folder for "Block/goose"). The `sessions` row gives the working folder; each `messages` row is one
message (role user or assistant) whose content_json is a list of typed blocks. A shell call is a toolRequest block
(name "developer__shell", arguments.command) answered by a toolResponse block with the same id; the response's
structuredContent carries the process exit code as a number, which is the only exit this reader uses. A recorded exit
of 0 on a command that holds `;`, `||`, `|`, a lone `&` or a newline is the last command's status alone, so it is
"unknown - compound command"; `&&` is the shell's own status and is read as it is. No exit text is ever parsed.

Not read: the usage ledger, session metadata other than the folder, extension data, images, and any session of
another schema version is read on the same columns with a gap that says so. The file is opened read-only; a Goose
that is writing to it may hold pages in its -wal file, which a read-only open sees only when that file is beside it.
The rows are read in Goose's own order (created_timestamp, then id). A row that is not a list of blocks is reported
as unreadable by its row id and skipped; a block of a type this table does not name is counted in unknown_types and
a tool it does not name is kept as a TOOL event and counted, never dropped silently.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .. import fsops
from ..model import Actor, Capture, Event, Gap, Kind, Status
from ..readers import FileEvents, store_source
from ..records import MAX_FILE_BYTES, MAX_RECORDS, ReadResult
from ..text import scrub

_TABLE = json.loads(Path(__file__).resolve().parent.parent.joinpath("data", "goose_tools.json")
                    .read_text(encoding="utf-8"))
_SHELL = frozenset(_TABLE["shell"])
_EDIT = frozenset(_TABLE["edit"])
_READ = frozenset(_TABLE["read"])
_BLOCKS = frozenset(_TABLE["block_types"])
_SEPARATOR = _TABLE["separator"]
SCHEMA_VERSION = 18  # CURRENT_SCHEMA_VERSION of the source read
NOT_READ = "goose_not_read"
UNREADABLE = "goose_rows_unreadable"
SCHEMA_DIFFERS = "goose_schema_differs"
UNKNOWN_EXIT = "unknown - compound command"
_HALF = 4000
_CUT_MARK = "\n...\n"
_MILLISECONDS = 10_000_000_000  # the source's own threshold between seconds and milliseconds


class _Refused(Exception):
    """The database is not read; the message completes "The Goose database was not read: ..."."""


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None) -> FileEvents:
    """The events of the session `session_id` in the sessions.db at source; session_dir and root are accepted for the
    reader keywords and unused. A database that is not read gives one gap and no events."""
    try:
        folder, rows, version = _load(os.fspath(source), session_id)
    except _Refused as exc:
        return _refused(str(exc))
    builder = _Builder(session_id, agent_id, parent_agent_id, actor, source_name, folder)
    unreadable = builder.run(rows)
    gaps = []
    if unreadable:
        many = len(unreadable)
        gaps.append(Gap(UNREADABLE, f"{many} Goose message row{'s' if many != 1 else ''} could not be read and "
                                    f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
    if version is not None and version != SCHEMA_VERSION:
        gaps.append(Gap(SCHEMA_DIFFERS, f"The database is schema version {version}; this reader was built from "
                                        f"version {SCHEMA_VERSION}.", (), None, None))
    digest = hashlib.sha256(json.dumps([list(row) for _, row in rows], default=str).encode("utf-8")).hexdigest()
    result = ReadResult(records=[], unreadable_lines=unreadable, held_last_line=False, sha256=digest)
    return FileEvents(events=builder.events(), version=None, gaps=gaps, unknown_types=dict(builder.unknown),
                      invisible_removed=builder.removed, read=result)


def _refused(reason: str) -> FileEvents:
    """No events, one gap that says why the database was not read."""
    gap = Gap(NOT_READ, f"The Goose database was not read: {reason}.", ("every",), None, None)
    return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0,
                      read=ReadResult(records=[], unreadable_lines=[], held_last_line=False, sha256="",
                                      refused=reason))


def _load(path: str, session_id: str) -> tuple[str | None, list[tuple[int, tuple]], int | None]:
    """The session's working folder, its message rows as (row id, row) and the schema version; _Refused otherwise."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise _Refused(f"it could not be opened ({exc.strerror})") from exc
    if fsops.is_link(info):
        raise _Refused("it is a link")
    if not stat.S_ISREG(info.st_mode):
        raise _Refused("it is not a regular file")
    if info.st_size > MAX_FILE_BYTES:
        raise _Refused(f"it is larger than {MAX_FILE_BYTES} bytes")
    try:
        connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    except sqlite3.Error as exc:
        raise _Refused(f"it could not be opened ({exc})") from exc
    try:
        connection.text_factory = lambda raw: raw.decode("utf-8", "replace")
        session = connection.execute("SELECT working_dir FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if session is None:
            raise _Refused("it holds no session with that id")
        rows = connection.execute(
            "SELECT id, message_id, role, content_json, created_timestamp, metadata_json FROM messages "
            "WHERE session_id = ? ORDER BY created_timestamp, id LIMIT ?", (session_id, MAX_RECORDS)).fetchall()
        version = _version(connection)
    except sqlite3.Error as exc:
        raise _Refused(f"it is not a Goose session database ({exc})") from exc
    finally:
        connection.close()
    folder = session[0] if isinstance(session[0], str) else None
    return folder, [(row[0], row) for row in rows], version


def _version(connection) -> int | None:
    """The highest schema version the database records, or None when it records none."""
    try:
        value = connection.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    except sqlite3.Error:
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _compound(command: str) -> bool:
    """Whether a command line holds an unquoted `;`, `||`, `|`, lone `&` or newline: its status is then one command's,
    not the whole line's. `&&` alone is not compound. A quote or a backslash that cannot be read to its end leaves
    the rest of the line unjudged, which counts as compound."""
    i, size = 0, len(command)
    while i < size:
        char = command[i]
        if char == "\\":
            i += 2
            continue
        if char in "'\"":
            end = command.find(char, i + 1)
            while char == '"' and end > 0 and command[end - 1] == "\\":
                end = command.find(char, end + 1)
            if end < 0:
                return True
            i = end + 1
            continue
        if char in ";|\n":
            return True
        if char == "&":
            if command[i + 1:i + 2] == "&":
                i += 2
                continue
            return True
        i += 1
    return False


def _cut(text: str) -> str:
    """Head and tail of long output, joined by an ellipsis line."""
    return text if len(text) <= 2 * _HALF else text[:_HALF] + _CUT_MARK + text[-_HALF:]


def _stamp(value) -> str:
    """The ISO time of a created_timestamp, which is seconds or milliseconds; empty when it is neither."""
    if isinstance(value, bool) or not isinstance(value, int):
        return ""
    seconds = value // 1000 if value > _MILLISECONDS else value
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return ""


def _int(value) -> int | None:
    """value when it is a whole number and no boolean, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _first_str(*values) -> str | None:
    return next((v for v in values if isinstance(v, str)), None)


class _Builder:
    """State for one pass over one session's rows."""

    def __init__(self, session_id, agent_id, parent_agent_id, actor, source_name, folder):
        self.session_id, self.agent_id, self.parent_agent_id = session_id, agent_id, parent_agent_id
        self.actor, self.source_name, self.folder = actor, source_name, folder
        self.slots: list[list[Event]] = []
        self.pending: dict[str, tuple[int, int, str, dict, str]] = {}
        self.unknown: Counter[str] = Counter()
        self.removed = 0

    def events(self) -> list[Event]:
        return [event for slot in self.slots for event in slot]

    def run(self, rows: list[tuple[int, tuple]]) -> list[int]:
        """Walk the rows once; the ids of the rows that are not read, then calls with no result are closed."""
        unreadable = []
        for number, row in rows:
            blocks = _blocks(row[3])
            if blocks is None or row[2] not in _TABLE["roles"]:
                unreadable.append(number)
                continue
            meta = _meta(row[5])
            stamp = _stamp(row[4])
            for block in blocks:
                self._block(number, row[2], meta, stamp, block)
        for call_id, (slot, number, stamp, request, name) in self.pending.items():
            self.slots[slot].extend(self._tool(number, stamp, call_id, name, request, None))
        return unreadable

    def _clean(self, text: str) -> str:
        cleaned, dropped = scrub(text)
        self.removed += dropped
        return cleaned

    def _event(self, number: int, stamp: str, kind: Kind, detail: dict, *, status: Status = Status.COMPLETED,
               capture: Capture = Capture.FULL, tool_id: str | None = None, name: str = "") -> Event:
        return Event(-1, stamp, kind, self.session_id, self.agent_id, self.parent_agent_id, self.actor,
                     store_source(self.source_name, number), status, capture, tool_id, name, detail)

    def _add(self, *events: Event) -> None:
        self.slots.append(list(events))

    def _block(self, number: int, role: str, meta: dict, stamp: str, block) -> None:
        """One content block: text becomes TEXT or HUMAN, a tool request waits for its response."""
        kind = block.get("type") if isinstance(block, dict) else None
        if kind not in _BLOCKS:
            self.unknown[self._clean(kind) if isinstance(kind, str) else "(no type)"] += 1
            return
        if kind == "text" and isinstance(block.get("text"), str) and block["text"].strip():
            text = self._clean(block["text"])
            if role == "assistant":
                self._add(self._event(number, stamp, Kind.TEXT, {"text": text}))
            elif not meta.get("turnContext") and not meta.get("compactionSummary"):
                self._add(self._event(number, stamp, Kind.HUMAN, {"text": text, "typed": True}))
        elif kind == "toolRequest" and isinstance(block.get("id"), str):
            self._request(number, stamp, block)
        elif kind == "toolResponse" and isinstance(block.get("id"), str):
            self._response(number, stamp, block)

    def _request(self, number: int, stamp: str, block: dict) -> None:
        call = block.get("toolCall")
        value = call.get("value") if isinstance(call, dict) and call.get("status") == "success" else None
        name = value.get("name") if isinstance(value, dict) and isinstance(value.get("name"), str) else ""
        arguments = value.get("arguments") if isinstance(value, dict) else None
        request = {"arguments": arguments if isinstance(arguments, dict) else {}, "failed": value is None}
        self.pending[block["id"]] = (len(self.slots), number, stamp, request, name)
        self.slots.append([])

    def _response(self, number: int, stamp: str, block: dict) -> None:
        waiting = self.pending.pop(block["id"], None)
        if waiting is None:
            self.unknown["toolResponse without request"] += 1
            return
        slot, req_number, req_stamp, request, name = waiting
        result = block.get("toolResult")
        self.slots[slot].extend(self._tool(req_number, req_stamp, block["id"], name, request, result))

    def _tool(self, number: int, stamp: str, call_id: str, name: str, request: dict, result) -> list[Event]:
        """The events of one call: SHELL, EDIT, READ or a plain TOOL; result is None when it never got one."""
        extension, _, tool = name.partition(_SEPARATOR) if _SEPARATOR in name else ("", "", name)
        name = self._clean(name)
        arguments = {k: v for k, v in request["arguments"].items() if isinstance(k, str)}
        if extension != _TABLE["extension"]:
            self.unknown[f"tool:{name}"] += 1
            return [self._event(number, stamp, Kind.TOOL, {"input_keys": sorted(self._clean(k) for k in arguments),
                                                           "read_only_hint": None},
                                status=_outcome(result)[0], tool_id=call_id, name=name)]
        if tool in _SHELL:
            return [self._shell(number, stamp, call_id, name, arguments, result)]
        status = _outcome(result)[0] if not request["failed"] else Status.FAILED
        if tool in _EDIT:
            return [self._event(number, stamp, Kind.EDIT, self._edit(tool, arguments), status=status,
                                tool_id=call_id, name=name)]
        if tool in _READ:
            path = _first_str(*(arguments.get(k) for k in _TABLE["read_keys"])) or ""
            return [self._event(number, stamp, Kind.READ, {"path_or_pattern": self._clean(path)}, status=status,
                                tool_id=call_id, name=name)]
        self.unknown[f"tool:{name}"] += 1
        return [self._event(number, stamp, Kind.TOOL, {"input_keys": sorted(self._clean(k) for k in arguments),
                                                       "read_only_hint": None}, status=status, tool_id=call_id,
                            name=name)]

    def _edit(self, tool: str, arguments: dict) -> dict:
        """EDIT detail with the keys the Claude Code reader gives an edit; Goose records no hunks."""
        path = self._clean(_first_str(arguments.get("path")) or "")
        if tool == "write":
            old, new = None, _first_str(arguments.get("content"))
        else:
            old, new = _first_str(arguments.get("before")), _first_str(arguments.get("after"))
        old, new = (self._clean(x) if x is not None else None for x in (old, new))
        return {"path": path, "tool": tool, "old": old, "new": new, "create": False, "hunks": None,
                "replace_all": False, "old_starts": [] if old is None else [old.split("\n")[0]],
                "new_starts": [] if new is None else [new.split("\n")[0]]}

    def _shell(self, number: int, stamp: str, call_id: str, name: str, arguments: dict, result) -> Event:
        """A SHELL event: the recorded exit code when it proves something, else unknown with the reason."""
        command = self._clean(_first_str(arguments.get("command")) or "")
        status, flagged, structured, text = _outcome(result)
        recorded = _int(structured.get("exit_code")) if structured is not None else None
        note = None
        exit_code = None
        if result is None:
            status = Status.NO_RESULT
        elif recorded is not None and recorded != 0:
            exit_code, status = recorded, Status.FAILED
        elif recorded == 0:
            if flagged:
                status, note = Status.NO_RESULT, "unknown - recorded 0 but the call is flagged as an error"
            elif _compound(command):
                status, note = Status.NO_RESULT, UNKNOWN_EXIT
            else:
                exit_code, status = 0, Status.COMPLETED
        elif flagged:
            status = Status.FAILED
        else:
            status = Status.NO_RESULT
        cut = structured is not None and (structured.get("output_truncated") is True
                                          or (_int(structured.get("capture_dropped_bytes")) or 0) > 0)
        detail = {"command": command, "cwd": self._clean(self.folder) if self.folder else None,
                  "exit_code": exit_code, "output": _cut(self._clean(text)), "background": False,
                  "background_task_id": None, "persisted_path": None, "full_output_available": False,
                  "exit_evidence": "numeric" if exit_code is not None else "none"}
        if note is not None:
            detail["exit_note"] = note
        return self._event(number, stamp, Kind.SHELL, detail, status=status,
                           capture=Capture.TRUNCATED if cut else Capture.FULL, tool_id=call_id, name=name)


def _outcome(result) -> tuple[Status, bool, dict | None, str]:
    """(status, whether the call is flagged as an error, structuredContent, text) of a stored toolResult. A call that
    never ran (status error) or is flagged isError failed; a result that is neither is only "returned"."""
    if not isinstance(result, dict):
        return Status.NO_RESULT, False, None, ""
    if result.get("status") != "success":
        message = result.get("error")
        return Status.FAILED, True, None, message if isinstance(message, str) else ""
    value = result.get("value")
    if not isinstance(value, dict):
        return Status.NO_RESULT, False, None, ""
    structured = value.get("structuredContent")
    texts = [b["text"] for b in value.get("content", []) if isinstance(b, dict) and isinstance(b.get("text"), str)] \
        if isinstance(value.get("content"), list) else []
    flagged = value.get("isError") is True
    return (Status.FAILED if flagged else Status.COMPLETED, flagged,
            structured if isinstance(structured, dict) else None, "\n".join(texts))


def _blocks(content_json) -> list | None:
    """The list of blocks in a row's content_json, or None when it is not a JSON list."""
    if not isinstance(content_json, str):
        return None
    try:
        value = json.loads(content_json)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) else None


def _meta(metadata_json) -> dict:
    """A row's metadata object, or an empty one when it is missing or not an object."""
    if not isinstance(metadata_json, str):
        return {}
    try:
        value = json.loads(metadata_json)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}
