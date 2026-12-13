"""Read a Kimi Code (Kimi CLI) session's context.jsonl into the events a Claude Code transcript gives.

Source: built from vendor source MoonshotAI/kimi-cli@9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82, read 2026-12-13; not witnessed
That commit is release 1.52.0. No real session was seen: the fixtures are written by hand from that source.

A session is a folder ~/.kimi/sessions/<md5 of the work folder>/<session id>/ ($KIMI_SHARE_DIR replaces ~/.kimi) with
context.jsonl (one message per line: user, assistant with tool_calls, tool with tool_call_id; internal lines have a role
that starts with "_") and wire.jsonl. A tool call's only recorded outcome is the is_error flag of its ToolResult in
wire.jsonl: Kimi writes no exit number anywhere but into the result's text, and that text is never read for one. So a
shell event never has an exit_code: it is "none" evidence, failed when the flag says so, and with no flag or no
wire.jsonl its outcome is not known. A command that contains ";" is never reported as completed on that flag alone, as
the exit of a later statement may be what it records. The folder a command ran in is the work folder of kimi.json
(the one whose md5 names the session's parent folder); no result carries one. Lines that are not whole JSON objects are
reported, never raised on; roles that are not known are counted in unknown_types. Nothing is wired to this module yet.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from hashlib import md5
from pathlib import Path

from ..model import Actor, Capture, Event, Gap, Kind, Source, Status
from ..readers import FileEvents
from ..records import MAX_LINE_BYTES, RawRecord, Refused, read_jsonl, read_small
from ..text import scrub

_DATA = json.loads(Path(__file__).resolve().parent.parent.joinpath("data", "kimi_session.json")
                   .read_text(encoding="utf-8"))
_HANDLED = frozenset(_DATA["handled_roles"])
_IGNORED = frozenset(_DATA["ignored_roles"])
_SHELL = frozenset(_DATA["tools"]["shell"])
_WRITE = frozenset(_DATA["tools"]["write"])
_REPLACE = frozenset(_DATA["tools"]["replace"])
_READ = frozenset(_DATA["tools"]["read"])
_WEB = frozenset(_DATA["tools"]["web"])
_SYSTEM_TEXT = tuple(_DATA["system_text_prefixes"])
_RESULT_TYPE = _DATA["wire_result_type"]
_HALF = 4000
_CUT = "\n...\n"
COMPOUND = "unknown — compound command"
UNREADABLE = "kimi_lines_unreadable"
NOT_READ = "kimi_not_read"
NOT_WITNESSED = "kimi_not_witnessed"
_NOT_WITNESSED_TEXT = ("This reader was built from the vendor's source, not from a session that was seen running; "
                       "its fixtures are written by hand.")
_MD5 = re.compile(r"(?:[A-Za-z0-9]+_)?[0-9a-f]{32}")


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None, max_records: int | None = None) -> FileEvents:
    """The events of one context.jsonl; wire.jsonl beside it supplies each tool call's is_error flag and time."""
    path = Path(os.fspath(source))
    result = read_jsonl(path, root=root, max_records=max_records)
    if result.refused is not None:
        gap = Gap(NOT_READ, f"The Kimi context file was not read: {result.refused}.", ("every",), None, None)
        return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0, read=result)
    outcomes = _wire(path.with_name("wire.jsonl"), root)
    reader = _Reader(session_id, agent_id, parent_agent_id, actor, source_name, _work_dir(path, root), outcomes)
    reader.run(result.records)
    gaps = list(reader.gaps)
    if result.unreadable_lines:
        many = len(result.unreadable_lines)
        gaps.append(Gap(UNREADABLE, f"{many} context line{'s' if many != 1 else ''} could not be read and "
                                    f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
    gaps.append(Gap(NOT_WITNESSED, _NOT_WITNESSED_TEXT, (), None, None))
    return FileEvents(events=reader.events(), version=None, gaps=gaps, unknown_types=dict(reader.unknown),
                      invisible_removed=reader.removed, read=result)


def _wire(path: Path, root) -> dict[str, tuple[bool, str]]:
    """tool_call_id to (is_error, time as UTC text) from the ToolResult lines of wire.jsonl; {} when it is missing."""
    try:
        read_wire = read_jsonl(path, root=root)
    except OSError:
        return {}
    found: dict[str, tuple[bool, str]] = {}
    for record in read_wire.records:
        message = record.data.get("message")
        payload = message.get("payload") if isinstance(message, dict) else None
        if not isinstance(message, dict) or message.get("type") != _RESULT_TYPE or not isinstance(payload, dict):
            continue
        value = payload.get("return_value")
        call_id = payload.get("tool_call_id")
        flag = value.get("is_error") if isinstance(value, dict) else None
        if isinstance(call_id, str) and type(flag) is bool:
            found[call_id] = (flag, _utc(record.data.get("timestamp")))
    return found


def _utc(stamp) -> str:
    """A wire timestamp (seconds since the epoch) as ISO text in UTC, or empty."""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return ""


def _work_dir(context: Path, root) -> str | None:
    """The work folder whose md5 names the session's parent folder, from kimi.json three folders above the file."""
    try:
        parts = context.resolve().parents
        bucket, share = parts[1].name, parts[3]
        data = json.loads(read_small(share / "kimi.json", root, MAX_LINE_BYTES).decode("utf-8"))
    except (IndexError, Refused, OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None
    listed = data.get("work_dirs") if isinstance(data, dict) else None
    for entry in listed if isinstance(listed, list) else []:
        where = entry.get("path") if isinstance(entry, dict) else None
        if isinstance(where, str) and _MD5.fullmatch(bucket) and bucket.endswith(md5(where.encode("utf-8")).hexdigest()):
            return where
    return None


class _Reader:
    """State for one pass over one context file."""

    def __init__(self, session_id, agent_id, parent_agent_id, actor, source_name, cwd, outcomes):
        self.session_id, self.agent_id, self.parent_agent_id = session_id, agent_id, parent_agent_id
        self.actor, self.source_name, self.cwd, self.outcomes = actor, source_name, cwd, outcomes
        self.slots: list[list[Event]] = []
        self.pending: dict[str, tuple[int, RawRecord, dict]] = {}  # call id -> (slot, assistant record, tool call)
        self.unknown: Counter[str] = Counter()
        self.gaps: list[Gap] = []
        self.removed = 0

    def events(self) -> list[Event]:
        return [event for slot in self.slots for event in slot]

    def run(self, records: list[RawRecord]) -> None:
        for record in records:
            role = record.data.get("role")
            if not isinstance(role, str):
                self.gaps.append(Gap("kimi_no_role", f"{self.source_name} line {record.line} has no role and was not "
                                     "used.", (), None, None))
            elif role in _HANDLED:
                getattr(self, "_" + role)(record)
            elif role not in _IGNORED:
                self.unknown[self._clean(role)] += 1
        for slot, record, call in self.pending.values():
            self.slots[slot] = self._call(record, call, None)

    def _clean(self, value):
        if isinstance(value, str):
            text, dropped = scrub(value)
            self.removed += dropped
            return text
        if isinstance(value, list):
            return [self._clean(v) for v in value]
        if isinstance(value, dict):
            return {k: self._clean(v) for k, v in value.items()}
        return value

    def _event(self, record: RawRecord, kind: Kind, detail: dict, *, stamp: str = "", status=Status.COMPLETED,
               tool_use_id=None, name: str = "") -> Event:
        return Event(-1, stamp, kind, self.session_id, self.agent_id, self.parent_agent_id, self.actor,
                     Source(self.source_name, record.line), status, Capture.FULL, self._clean(tool_use_id),
                     self._clean(name), self._clean(detail))

    def _add(self, *events: Event) -> int:
        self.slots.append(list(events))
        return len(self.slots) - 1

    def _user(self, record: RawRecord) -> None:
        text = _text(record.data.get("content"))
        if text.strip() and not text.lstrip().startswith(_SYSTEM_TEXT):  # checkpoints and reminders are the system's
            self._add(self._event(record, Kind.HUMAN, {"text": self._clean(text), "typed": True}))

    def _assistant(self, record: RawRecord) -> None:
        text = _text(record.data.get("content"))
        if text.strip():
            self._add(self._event(record, Kind.TEXT, {"text": self._clean(text)}))
        calls = record.data.get("tool_calls")
        for call in calls if isinstance(calls, list) else []:
            call_id = call.get("id") if isinstance(call, dict) else None
            if not isinstance(call_id, str) or not isinstance(call.get("function"), dict):
                self.gaps.append(Gap("kimi_bad_tool_call", f"{self.source_name} line {record.line} holds a tool call "
                                     "that is not whole; it was not used.", (), None, None))
                continue
            if call_id in self.pending:
                slot, earlier, was = self.pending.pop(call_id)
                self.slots[slot] = self._call(earlier, was, None)
            self.pending[call_id] = (self._add(), record, call)

    def _tool(self, record: RawRecord) -> None:
        call_id = record.data.get("tool_call_id")
        if not isinstance(call_id, str) or call_id not in self.pending:
            self.gaps.append(Gap("kimi_orphan_result", f"{self.source_name} line {record.line} answers a tool call "
                                 "that was not seen; it was not used.", (), None, None))
            return
        slot, call_record, call = self.pending.pop(call_id)
        self.slots[slot] = self._call(call_record, call, record)

    def _call(self, call_record: RawRecord, call: dict, result: RawRecord | None) -> list[Event]:
        function = call["function"]
        name = function.get("name") if isinstance(function.get("name"), str) else ""
        args = _arguments(function.get("arguments"))
        if args is None:
            self.gaps.append(Gap("kimi_bad_arguments", f"{self.source_name} line {call_record.line}: the arguments of "
                                 f"call {self._clean(call['id'])} are not a JSON object; the call was kept without them.",
                                 (), None, None))
            args = {}
        flag, stamp = self.outcomes.get(call["id"], (None, ""))
        failed = Status.FAILED if flag else (Status.COMPLETED if flag is False else Status.NO_RESULT)
        status = failed if result is not None else Status.NO_RESULT
        use = call["id"]
        if name in _SHELL:
            return [self._shell(call_record, name, args, result, flag, stamp, use)]
        if name in _WRITE:
            return [self._event(call_record, Kind.EDIT, _edit(name, _str(args.get("path")), None,
                                                              args.get("content"), args.get("mode") != "append"),
                                stamp=stamp, status=status, tool_use_id=use, name=name)]
        if name in _REPLACE:
            edits = args.get("edit")
            pairs = [e for e in (edits if isinstance(edits, list) else [edits]) if isinstance(e, dict)]
            old = "\n".join(_str(e.get("old")) for e in pairs) if pairs else None
            new = "\n".join(_str(e.get("new")) for e in pairs) if pairs else None
            detail = _edit(name, _str(args.get("path")), old, new, False)
            detail["replace_all"] = any(e.get("replace_all") is True for e in pairs)
            detail["old_starts"] = [_str(e.get("old")).split("\n")[0] for e in pairs]
            detail["new_starts"] = [_str(e.get("new")).split("\n")[0] for e in pairs]
            return [self._event(call_record, Kind.EDIT, detail, stamp=stamp, status=status, tool_use_id=use, name=name)]
        if name in _READ:
            where = _str(args.get("path")) or _str(args.get("pattern"))
            return [self._event(call_record, Kind.READ, {"path_or_pattern": where}, stamp=stamp, status=status,
                                tool_use_id=use, name=name)]
        if name in _WEB:
            return [self._event(call_record, Kind.WEB, {"url_or_query": _str(args.get("url")) or _str(args.get("query"))},
                                stamp=stamp, status=status, tool_use_id=use, name=name)]
        return [self._event(call_record, Kind.TOOL, {"input_keys": sorted(str(k) for k in args),
                                                     "read_only_hint": None}, stamp=stamp, status=status,
                            tool_use_id=use, name=name)]

    def _shell(self, call_record, name, args, result, flag, stamp, use) -> Event:
        command = _str(args.get("command"))
        background = args.get("run_in_background") is True
        note = None
        if result is None or background or flag is None:
            status = Status.NO_RESULT
        elif flag:
            status = Status.FAILED
        elif ";" in command:
            status, note = Status.NO_RESULT, COMPOUND
        else:
            status = Status.COMPLETED
        output = _cut(self._clean(_text(result.data.get("content")))) if result is not None else ""
        detail = {"command": command, "cwd": self.cwd, "exit_code": None, "output": output, "background": background,
                  "background_task_id": None, "persisted_path": None, "full_output_available": False,
                  "exit_evidence": "none"}
        if note:
            detail["exit_note"] = note
        return self._event(call_record, Kind.SHELL, detail, stamp=stamp, status=status, tool_use_id=use, name=name)


def _arguments(raw) -> dict | None:
    """The arguments of a tool call: a JSON object in text (null or empty is none given); None when it is not one."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _str(value) -> str:
    return value if isinstance(value, str) else ""


def _text(content) -> str:
    """The text parts of a message's content (a string, or a list of parts) joined by newlines."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(part["text"] for part in content
                     if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str))


def _cut(text: str, half: int = _HALF) -> str:
    return text if len(text) <= 2 * half else text[:half] + _CUT + text[-half:]


def _edit(name: str, path: str, old, new, create: bool) -> dict:
    old = old if isinstance(old, str) else None
    new = new if isinstance(new, str) else None
    return {"path": path, "tool": name, "old": old, "new": new, "create": create, "hunks": None, "replace_all": False,
            "old_starts": [] if old is None else [old.split("\n")[0]],
            "new_starts": [] if new is None else [new.split("\n")[0]]}
