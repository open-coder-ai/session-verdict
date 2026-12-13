"""Read one OpenCode session export into the FileEvents that the Claude Code reader returns.

An export is one JSON object with the tables session_v2, instruction_state, session_message and session_part. Each
row's data is a JSON-encoded string. Messages are read in seq order and each message's parts in ordinal order, joined
by message_id. Table and field names are in data/opencode_parts.json, not in this code.

Shell exit comes only from the tool state's metadata.exit, never from the output text. A missing exit, or a state that
is not completed, is "unknown". So is exit 0 on a compound command (one with a ";"): the agent appended a second command
to the line, so 0 is not the command's own status. The sample README (handoff/samples/v-d3-opencode) measured 9 of 9
shell exits as 0, failing runs included. reasoning parts are not claims and make no event. A row whose data is not a
JSON object is counted in a gap and not used; the export is never raised on.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..model import Actor, Capture, Event, Gap, Kind, Source, Status
from ..readers import FileEvents
from ..records import ReadResult
from ..text import scrub
from .recorded import _bytes, _Refused

_DATA = json.loads(Path(__file__).resolve().parent.parent.joinpath("data", "opencode_parts.json")
                   .read_text(encoding="utf-8"))
_TABLES = _DATA["tables"]
_F = _DATA["fields"]
_PART = _DATA["part_types"]
_TOOL_KINDS = {name: Kind(value) for name, value in _DATA["tool_kinds"].items()}
UNKNOWN = "unknown"
COMPOUND = "unknown — compound command"
UNREADABLE = "opencode_rows_unreadable"
NOT_READ = "opencode_export_not_read"


@dataclass
class _Ctx:
    """The ids every event carries, and what one pass counted."""

    session_id: str
    agent_id: str
    parent_agent_id: str | None
    actor: Actor
    source_name: str
    events: list[Event] = field(default_factory=list)
    unknown: Counter = field(default_factory=Counter)
    removed: int = 0
    bad_rows: int = 0

    def add(self, kind: Kind, name: str, detail: dict, status: Status, tool_id: str | None) -> None:
        """Append one event; its position is its place in the export."""
        position = len(self.events) + 1
        self.events.append(Event(-1, "", kind, self.session_id, self.agent_id, self.parent_agent_id, self.actor,
                                 Source(self.source_name, position), status, Capture.FULL, tool_id, name, detail))

    def clean(self, text: str) -> str:
        """The text with invisible format characters dropped, counted as the other readers count them."""
        cleaned, dropped = scrub(text)
        self.removed += dropped
        return cleaned


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None) -> FileEvents:
    """The events of one OpenCode export file; session_dir and root are accepted for the reader keywords and unused."""
    try:
        data = _bytes(os.fspath(source))
    except _Refused as exc:
        return _refused(str(exc))
    try:
        export = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _refused("it is not JSON")
    if not isinstance(export, dict) or any(not isinstance(export.get(name), list) for name in _TABLES.values()):
        return _refused("it does not hold the session tables as lists")
    ctx = _Ctx(session_id, agent_id, parent_agent_id, actor, source_name)
    parts = _parts_by_message(ctx, export[_TABLES["part"]])
    for message_id, role, _ in _messages(ctx, export[_TABLES["message"]]):
        if role == _DATA["idle_role"]:
            continue
        for part_id, part in parts.get(message_id, []):
            _part(ctx, part_id, part)
    gaps = []
    if ctx.bad_rows:
        many = ctx.bad_rows
        plural = many != 1
        gaps.append(Gap(UNREADABLE, f"{many} row{'s' if plural else ''} of the export could not be used: its data is "
                                    f"not a JSON object, or a part names no message. "
                                    f"{'They were' if plural else 'It was'} not used.", ("every",), None, None))
    read_result = ReadResult(records=[], unreadable_lines=[], held_last_line=False,
                             sha256=hashlib.sha256(data).hexdigest())
    return FileEvents(events=ctx.events, version=None, gaps=gaps, unknown_types=dict(ctx.unknown),
                      invisible_removed=ctx.removed, read=read_result)


def _refused(reason: str) -> FileEvents:
    """No events, one gap that says why the export was not read."""
    gap = Gap(NOT_READ, f"The OpenCode export was not read: {reason}.", ("every",), None, None)
    return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0,
                      read=ReadResult(records=[], unreadable_lines=[], held_last_line=False, sha256="",
                                      refused=reason))


def _decode(ctx: _Ctx, row) -> dict | None:
    """The row's data as a JSON object, or None: a data string that is not one is counted, never raised on."""
    value = row.get("data") if isinstance(row, dict) else None
    try:
        decoded = json.loads(value) if isinstance(value, str) else None
    except (ValueError, RecursionError):
        decoded = None
    if not isinstance(decoded, dict):
        ctx.bad_rows += 1
        return None
    return decoded


def _field(row: dict, decoded: dict, key: str):
    """A value that the export keeps in the row's data, or else on the row itself."""
    return decoded[key] if key in decoded else row.get(key)


def _ident(row: dict, decoded: dict) -> str | None:
    """The row's id as a string, or None."""
    value = _field(row, decoded, "id")
    return value if isinstance(value, str) else None


def _messages(ctx: _Ctx, rows: list) -> list[tuple[str | None, object, dict]]:
    """(message id, role, data) for each readable message, in seq order; a seq that is not a number sorts last.

    The role is the row's type column (user, assistant, idle); it is looked up in the data too, for an export that
    keeps it there."""
    found = []
    for index, row in enumerate(rows):
        decoded = _decode(ctx, row)
        if decoded is None:
            continue
        seq = _field(row, decoded, _DATA["message_order"])
        order = (0, seq, index) if type(seq) is int else (1, 0, index)
        found.append((order, _ident(row, decoded), _field(row, decoded, _F["role"]), decoded))
    found.sort(key=lambda item: item[0])
    return [(ident, role, decoded) for _, ident, role, decoded in found]


def _parts_by_message(ctx: _Ctx, rows: list) -> dict[str, list[tuple[str | None, dict]]]:
    """The readable parts grouped by message id, each group in ordinal order."""
    groups: dict[str, list[tuple[tuple, str | None, dict]]] = {}
    for index, row in enumerate(rows):
        decoded = _decode(ctx, row)
        if decoded is None:
            continue
        parent = _field(row, decoded, _DATA["part_parent"])
        if not isinstance(parent, str):
            ctx.bad_rows += 1
            continue
        ordinal = _field(row, decoded, _DATA["part_order"])
        order = (0, ordinal, index) if type(ordinal) is int else (1, 0, index)
        groups.setdefault(parent, []).append((order, _ident(row, decoded), decoded))
    return {parent: [(ident, decoded) for _, ident, decoded in sorted(items, key=lambda item: item[0])]
            for parent, items in groups.items()}


def _part(ctx: _Ctx, part_id: str | None, part: dict) -> None:
    """One part: text becomes TEXT, tool becomes its kind, reasoning is dropped, anything else is counted."""
    kind = part.get(_F["type"])
    if kind == _PART["text"]:
        text = part.get(_F["text"])
        if isinstance(text, str):
            ctx.add(Kind.TEXT, "", {"text": ctx.clean(text)}, Status.COMPLETED, part_id)
        return
    if kind == _PART["reasoning"]:
        return
    if kind == _PART["tool"]:
        _tool(ctx, part_id, part)
        return
    ctx.unknown[f"part:{kind}"] += 1


def _tool(ctx: _Ctx, part_id: str | None, part: dict) -> None:
    """One tool part as the event its tool name gives; a tool with no kind here is kept as TOOL and counted."""
    name = part.get(_F["tool"]) if isinstance(part.get(_F["tool"]), str) else ""
    state = part.get(_F["state"]) if isinstance(part.get(_F["state"]), dict) else {}
    tool_input = state.get(_F["input"]) if isinstance(state.get(_F["input"]), dict) else {}
    output = _output(state)
    kind = _TOOL_KINDS.get(name)
    if kind is Kind.SHELL:
        _shell(ctx, part_id, state, tool_input, output)
    elif kind is Kind.EDIT:
        path = tool_input.get(_F["path"]) if isinstance(tool_input.get(_F["path"]), str) else ""
        old = tool_input.get(_F["old"]) if isinstance(tool_input.get(_F["old"]), str) else None
        new_text = tool_input.get(_F["new"], tool_input.get(_F["content"]))
        new = new_text if isinstance(new_text, str) else None
        detail = {"path": ctx.clean(path), "tool": name, "old": old, "new": new, "create": False, "hunks": None,
                  "replace_all": False, "old_starts": [], "new_starts": []}
        ctx.add(Kind.EDIT, name, detail, _state_status(state), part_id)
    elif kind is Kind.READ:
        path = tool_input.get(_F["path"]) if isinstance(tool_input.get(_F["path"]), str) else ""
        ctx.add(Kind.READ, name, {"path_or_pattern": ctx.clean(path)}, _state_status(state), part_id)
    else:
        ctx.unknown[f"tool:{name}"] += 1
        ctx.add(Kind.TOOL, name, {"tool": name, "output": ctx.clean(output)}, _state_status(state), part_id)


def _output(state: dict) -> str:
    """The tool's output text: the text of each state.content item, joined; empty when there is none."""
    items = state.get(_F["output"])
    if not isinstance(items, list):
        return ""
    texts = [item[_F["output_text"]] for item in items
             if isinstance(item, dict) and isinstance(item.get(_F["output_text"]), str)]
    return "".join(texts)


def _shell(ctx: _Ctx, part_id: str | None, state: dict, tool_input: dict, output: str) -> None:
    """A SHELL event whose exit is state.metadata.exit, unknown unless it is a completed exit on a simple command."""
    command = tool_input.get(_F["command"]) if isinstance(tool_input.get(_F["command"]), str) else None
    workdir = tool_input.get(_F["workdir"]) if isinstance(tool_input.get(_F["workdir"]), str) else None
    exit_code, label, evidence = _exit(command, state)
    if exit_code is None:  # the outcome is not known: FAILED only for an error state, else no result
        status = Status.FAILED if state.get(_F["status"]) == "error" else Status.NO_RESULT
    else:
        status = Status.COMPLETED if exit_code == 0 else Status.FAILED
    detail = {"command": ctx.clean(command or ""), "cwd": workdir, "exit_code": exit_code, "exit_label": label,
              "output": ctx.clean(output), "background": False, "background_task_id": None,
              "persisted_path": None, "full_output_available": False, "exit_evidence": evidence}
    ctx.add(Kind.SHELL, "shell", detail, status, part_id)


def _exit(command: str | None, state: dict) -> tuple[int | None, str, str]:
    """(exit code or None, its label, its evidence); the code is state.metadata.exit and is never read from output."""
    if state.get(_F["status"]) != "completed":
        return None, UNKNOWN, "none"
    if command is None:
        return None, UNKNOWN, "none"
    meta = state.get(_F["metadata"])
    number = meta.get(_F["exit"]) if isinstance(meta, dict) else None
    if type(number) is not int:
        return None, UNKNOWN, "none"
    if number == 0 and _DATA["compound_separator"] in command:
        # see the module docstring: the 0 is the appended command's status, so it is not the command's exit
        return None, COMPOUND, "none"
    return number, str(number), "numeric"


def _state_status(state: dict) -> Status:
    """COMPLETED for a completed state, FAILED for an error, else NO_RESULT: the call did not finish with a result."""
    word = state.get(_F["status"])
    if word == "completed":
        return Status.COMPLETED
    if word == "error":
        return Status.FAILED
    return Status.NO_RESULT
