"""Read an OpenHands (software-agent-sdk) conversation folder into the events a Claude Code transcript gives.

Source: built from vendor source OpenHands/software-agent-sdk@f6981870a2d10487edd3b577fca6a5f3cb69dd5f, read 2026-12-13; not witnessed
No real session was seen: the fixtures are written by hand from that source.

A conversation folder (by default <agent-server cwd>/workspace/conversations/<id>/) holds base_state.json and
events/event-<idx>-<event id>.json, one JSON object per file with a "kind" tag. A terminal call is an ActionEvent
(action.command) answered by an ObservationEvent whose observation carries a whole-number exit_code, which is the only
exit evidence used: output text is never read for one. -1 means the command had not finished, so it is unknown. A
command that contains ";" and recorded 0 is unknown, because a later statement may have set that 0.
Event files that are not whole JSON objects are listed as unreadable and skipped, never raised on. Event kinds this
reader does not know are counted in unknown_types. Nothing is wired to this module yet.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path

from ..model import Actor, Capture, Event, Gap, Kind, Source, Status
from ..readers import FileEvents
from ..records import MAX_LINE_BYTES, MAX_RECORDS, RawRecord, ReadResult, Refused, read_small
from ..text import scrub

_DATA = json.loads(Path(__file__).resolve().parent.parent.joinpath("data", "openhands_events.json")
                   .read_text(encoding="utf-8"))
_HANDLED = frozenset(_DATA["handled"])
_IGNORED = frozenset(_DATA["ignored"])
_SHELL = frozenset(_DATA["tools"]["shell"])
_EDITOR = frozenset(_DATA["tools"]["editor"])
_PATCH = frozenset(_DATA["tools"]["patch"])
_READ = frozenset(_DATA["tools"]["read"])
_FINISH = frozenset(_DATA["tools"]["finish"])
_EDIT_COMMANDS = frozenset(_DATA["editor_edit_commands"])
_READ_COMMANDS = frozenset(_DATA["editor_read_commands"])
_PATCH_HEADERS = tuple(_DATA["patch_headers"])
_UNFINISHED = _DATA["unfinished_exit"]
_NAME = re.compile(r"event-(\d{5,})-([0-9a-fA-F-]{8,})\.json")
_HALF = 4000
_CUT = "\n...\n"
COMPOUND = "unknown — compound command"
UNREADABLE = "openhands_events_unreadable"
NOT_READ = "openhands_not_read"
NOT_WITNESSED = "openhands_not_witnessed"
_NOT_WITNESSED_TEXT = ("This reader was built from the vendor's source, not from a session that was seen running; "
                       "its fixtures are written by hand.")


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None) -> FileEvents:
    """The events of one conversation folder; session_dir is accepted for the reader keywords and unused."""
    folder = Path(os.fspath(source))
    names = _event_names(folder)
    if names is None:
        return _refused("the events folder could not be listed")
    rows, unreadable, digest, removed = [], [], hashlib.sha256(), 0
    for number, path in names:
        try:
            if path.is_symlink():  # an event file is a plain file: a link could lead anywhere
                raise Refused("it is a link")
            raw = read_small(path, root, MAX_LINE_BYTES)
        except (Refused, OSError):
            unreadable.append(number)
            continue
        digest.update(raw)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            data = None
        if isinstance(data, dict) and isinstance(data.get("kind"), str):
            rows.append(RawRecord(number, data))
        else:
            unreadable.append(number)
    cwd = _cwd(folder, root)
    reader = _Reader(session_id, agent_id, parent_agent_id, actor, source_name, cwd)
    reader.run(rows)
    gaps = list(reader.gaps)
    if unreadable:
        many = len(unreadable)
        gaps.append(Gap(UNREADABLE, f"{many} event file{'s' if many != 1 else ''} could not be read and "
                                    f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
    gaps.append(Gap(NOT_WITNESSED, _NOT_WITNESSED_TEXT, (), None, None))
    read_result = ReadResult(records=rows, unreadable_lines=unreadable, held_last_line=False,
                             sha256=digest.hexdigest())
    return FileEvents(events=reader.events(), version=None, gaps=gaps, unknown_types=dict(reader.unknown),
                      invisible_removed=reader.removed + removed, read=read_result)


def _refused(reason: str) -> FileEvents:
    """No events, one gap that says why nothing was read."""
    gap = Gap(NOT_READ, f"The OpenHands conversation was not read: {reason}.", ("every",), None, None)
    return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0,
                      read=ReadResult(records=[], unreadable_lines=[], held_last_line=False, sha256="",
                                      refused=reason))


def _event_names(folder: Path) -> list[tuple[int, Path]] | None:
    """The event files of the folder as (index, path) in index order; files that do not follow the name are not events."""
    try:
        listing = sorted(os.listdir(folder / "events"))
    except OSError:
        return None
    found = []
    for name in listing[:MAX_RECORDS]:
        match = _NAME.fullmatch(name)
        if match:
            found.append((int(match.group(1)), folder / "events" / name))
    return sorted(found, key=lambda item: item[0])


def _cwd(folder: Path, root) -> str | None:
    """workspace.working_dir of base_state.json when it is there as text, else None."""
    try:
        data = json.loads(read_small(folder / "base_state.json", root, MAX_LINE_BYTES).decode("utf-8"))
    except (Refused, OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None
    workspace = data.get("workspace") if isinstance(data, dict) else None
    where = workspace.get("working_dir") if isinstance(workspace, dict) else None
    return where if isinstance(where, str) and where else None


class _Reader:
    """State for one pass over one conversation."""

    def __init__(self, session_id, agent_id, parent_agent_id, actor, source_name, cwd):
        self.session_id, self.agent_id, self.parent_agent_id = session_id, agent_id, parent_agent_id
        self.actor, self.source_name, self.cwd = actor, source_name, cwd
        self.slots: list[list[Event]] = []
        self.pending: dict[str, tuple[int, RawRecord]] = {}  # tool_call_id -> (slot, the action record)
        self.unknown: Counter[str] = Counter()
        self.gaps: list[Gap] = []
        self.removed = 0

    def events(self) -> list[Event]:
        return [event for slot in self.slots for event in slot]

    def run(self, rows: list[RawRecord]) -> None:
        for record in rows:
            kind = record.data["kind"]
            if kind in _HANDLED:
                getattr(self, "_" + kind)(record)
            elif kind not in _IGNORED:
                self.unknown[self._clean(kind)] += 1
        for slot, record in self.pending.values():
            self.slots[slot] = self._call(record, None)

    def _clean(self, value):
        """Scrub every string in value, counting what was removed."""
        if isinstance(value, str):
            text, dropped = scrub(value)
            self.removed += dropped
            return text
        if isinstance(value, list):
            return [self._clean(v) for v in value]
        if isinstance(value, dict):
            return {k: self._clean(v) for k, v in value.items()}
        return value

    def _event(self, record: RawRecord, kind: Kind, detail: dict, *, status=Status.COMPLETED, capture=Capture.FULL,
               tool_use_id=None, name: str = "") -> Event:
        stamp = record.data.get("timestamp")
        return Event(-1, self._clean(stamp) if isinstance(stamp, str) else "", kind, self.session_id, self.agent_id,
                     self.parent_agent_id, self.actor, Source(self.source_name, record.line), status, capture,
                     self._clean(tool_use_id), self._clean(name), self._clean(detail))

    def _add(self, *events: Event) -> int:
        self.slots.append(list(events))
        return len(self.slots) - 1

    # records ---------------------------------------------------------------------------------------------------

    def _MessageEvent(self, record: RawRecord) -> None:
        message = record.data.get("llm_message")
        text = _text(message.get("content")) if isinstance(message, dict) else ""
        source = record.data.get("source")
        if source == "user":
            self._add(self._event(record, Kind.HUMAN, {"text": text, "typed": True}))
        elif source == "agent":
            self._add(self._event(record, Kind.TEXT, {"text": text}))
        else:
            self.unknown[f"MessageEvent:{self._clean(str(source))}"] += 1

    def _ActionEvent(self, record: RawRecord) -> None:
        call_id = record.data.get("tool_call_id")
        if not isinstance(call_id, str):
            self.gaps.append(Gap("openhands_action_without_id", f"Event {record.line} is an action with no tool_call_id "
                                 "and was kept without a result.", (), None, None))
            self._add(*self._call(record, None))
            return
        if call_id in self.pending:  # the same id again: the earlier call never got a result
            slot, earlier = self.pending.pop(call_id)
            self.slots[slot] = self._call(earlier, None)
        self.pending[call_id] = (self._add(), record)

    def _ObservationEvent(self, record: RawRecord) -> None:
        call_id = record.data.get("tool_call_id")
        if not isinstance(call_id, str) or call_id not in self.pending:
            self.gaps.append(Gap("openhands_orphan_result", f"Event {record.line} answers a tool call that was not "
                                 "seen; it was not used.", (), None, None))
            return
        slot, call = self.pending.pop(call_id)
        self.slots[slot] = self._call(call, record)

    _UserRejectObservation = _AgentErrorEvent = _ObservationEvent  # a refusal or an error also answers a call

    # calls -----------------------------------------------------------------------------------------------------

    def _call(self, call: RawRecord, result: RawRecord | None) -> list[Event]:
        name = call.data.get("tool_name") if isinstance(call.data.get("tool_name"), str) else ""
        action = call.data.get("action") if isinstance(call.data.get("action"), dict) else {}
        observation = _observation(result)
        failed = result is not None and (result.data["kind"] != "ObservationEvent" or observation.get("is_error") is True)
        call_id = call.data.get("tool_call_id") if isinstance(call.data.get("tool_call_id"), str) else None
        if name in _SHELL:
            return [self._shell(call, name, action, observation, result, failed, call_id)]
        if name in _FINISH:
            message = action.get("message")
            return [self._event(call, Kind.TEXT, {"text": message if isinstance(message, str) else ""},
                                tool_use_id=call_id, name=name)]
        status = Status.NO_RESULT if result is None else (Status.FAILED if failed else Status.COMPLETED)
        if name in _EDITOR:
            command = action.get("command")
            if command in _EDIT_COMMANDS:
                return [self._event(call, Kind.EDIT, _editor_detail(name, action, observation), status=status,
                                    tool_use_id=call_id, name=name)]
            if command in _READ_COMMANDS:
                return [self._event(call, Kind.READ, {"path_or_pattern": _str(action.get("path"))}, status=status,
                                    tool_use_id=call_id, name=name)]
        if name in _PATCH:
            paths = _patch_paths(_str(action.get("patch")))
            if paths:
                return [self._event(call, Kind.EDIT, _edit(name, path, None, None, False), status=status,
                                    tool_use_id=call_id, name=name) for path in paths]
        if name in _READ:
            return [self._event(call, Kind.READ, {"path_or_pattern": _str(action.get("pattern") or action.get("path"))},
                                status=status, tool_use_id=call_id, name=name)]
        return [self._event(call, Kind.TOOL, {"input_keys": sorted(str(k) for k in action if k != "kind"),
                                              "read_only_hint": None}, status=status, tool_use_id=call_id, name=name)]

    def _shell(self, call, name, action, observation, result, failed, call_id) -> Event:
        command = _str(action.get("command"))
        number = _exit_number(observation) if result is not None else None
        note = None
        status = Status.NO_RESULT
        if result is not None:
            if number is None:
                status = Status.FAILED if failed else Status.NO_RESULT
            elif number != 0:
                status = Status.FAILED
            elif ";" in command:
                number, note = None, COMPOUND
                status = Status.FAILED if failed else Status.NO_RESULT
            else:
                status = Status.FAILED if failed else Status.COMPLETED
        metadata = observation.get("metadata") if isinstance(observation.get("metadata"), dict) else {}
        where = metadata.get("working_dir") if isinstance(metadata.get("working_dir"), str) else None
        output = _cut(self._clean(_text(observation.get("content")))) if result is not None else ""
        detail = {"command": command, "cwd": where or self.cwd, "exit_code": number, "output": output,
                  "background": False, "background_task_id": None, "persisted_path": None,
                  "full_output_available": False, "exit_evidence": "numeric" if number is not None else "none"}
        if note:
            detail["exit_note"] = note
        return self._event(call, Kind.SHELL, detail, status=status, tool_use_id=call_id, name=name)


def _observation(result: RawRecord | None) -> dict:
    """The observation object of a result record: an ObservationEvent's observation, or the error record itself."""
    if result is None:
        return {}
    inner = result.data.get("observation")
    if isinstance(inner, dict):
        return inner
    return {"is_error": True, "content": [{"type": "text", "text": _str(result.data.get("error"))}]}


def _exit_number(observation: dict) -> int | None:
    """The recorded exit number: observation.exit_code, else observation.metadata.exit_code; -1, null and anything that
    is not a whole number are unknown."""
    metadata = observation.get("metadata") if isinstance(observation.get("metadata"), dict) else {}
    for value in (observation.get("exit_code"), metadata.get("exit_code")):
        if type(value) is int and value != _UNFINISHED:
            return value
    return None


def _str(value) -> str:
    return value if isinstance(value, str) else ""


def _text(content) -> str:
    """The text parts of an OpenHands content list or string, joined by newlines."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(part["text"] for part in content
                     if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str))


def _cut(text: str, half: int = _HALF) -> str:
    return text if len(text) <= 2 * half else text[:half] + _CUT + text[-half:]


def _edit(name: str, path: str, old, new, create: bool) -> dict:
    return {"path": path, "tool": name, "old": old, "new": new, "create": create, "hunks": None, "replace_all": False,
            "old_starts": [] if old is None else [old.split("\n")[0]],
            "new_starts": [] if new is None else [new.split("\n")[0]]}


def _editor_detail(name: str, action: dict, observation: dict) -> dict:
    command, path = action.get("command"), _str(action.get("path")) or _str(observation.get("path"))
    if command == "create":
        old, new = None, action.get("file_text")
    elif command == "str_replace":
        old, new = action.get("old_str"), action.get("new_str")
    elif command == "insert":
        old, new = None, action.get("new_str")
    else:
        old, new = None, None
    create = command == "create" and observation.get("prev_exist") is not True
    return _edit(name, path, old if isinstance(old, str) else None, new if isinstance(new, str) else None, create)


def _patch_paths(patch: str) -> list[str]:
    """The paths a patch names in its file headers, in order."""
    return [line[len(head):].strip() for line in patch.splitlines() for head in _PATCH_HEADERS
            if line.startswith(head) and line[len(head):].strip()]
