"""Read one Codex rollout file (a JSONL transcript of a Codex session) into the events the Claude Code reader gives.

A shell command is an `exec` custom tool call whose input is JavaScript that calls `tools.exec_command({cmd, workdir})`.
Its result is the `CommandExecution` item that follows it, and that item carries the exit code and the folder. Only that
one object literal is read, by a small strict scanner: any other exec input is unknown and is never run. A file edit is
an `apply_patch` custom tool call whose input is the patch text (or a plain `tools.apply_patch("...")` call in an exec
script): each `*** Add/Update/Delete File:` path is one EDIT event, with the patch's own lines as its evidence. The
patch's result is not read, so an edit has no result. A line that is not a JSON object is reported and skipped, never
raised on; the file is read by records.read_jsonl, so its size, line and record caps hold. Nothing in the file is
executed.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from ..model import Actor, Capture, Event, Gap, Kind, Source, Status
from ..readers import FileEvents
from ..records import ReadResult, read_jsonl
from ..text import scrub
from .powershell import edit_detail, file_write, is_powershell_launcher, uses_powershell_syntax

_DATA = json.loads((Path(__file__).resolve().parents[1] / "data" / "codex_items.json").read_text(encoding="utf-8"))
_EXEC_TOOL = _DATA["exec_tool"]
_EXEC_KEYS = frozenset(_DATA["exec_keys"])
_ITEM_KINDS = {name: Kind(kind) for name, kind in _DATA["item_kinds"].items()}
_IGNORED_TOP = frozenset(_DATA["ignored_top_level"])
_IGNORED_EVENTS = frozenset(_DATA["ignored_event_msgs"])
_IGNORED_RESPONSES = frozenset(_DATA["ignored_response_items"])
NOT_READ = "codex_rollout_not_read"
UNREADABLE = "codex_lines_unreadable"
LEGACY = "codex_legacy_not_read"
POWERSHELL = "codex_powershell_not_read"
_LEGACY_TYPES = frozenset({"response:function_call", "event:exec_command_end", "event:agent_message",
                           "event:user_message"})
_HALF = 4000
_ESCAPES = {"\\": "\\", '"': '"', "'": "'", "n": "\n", "t": "\t", "r": "\r"}
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_CALL_START = re.compile(r"\s*(?:const\s+[A-Za-z_]\w*\s*=\s*)?(?:await\s+)?tools\."
                         + re.escape(_DATA["exec_function"]) + r"\(")
_CALL_END = re.compile(r"\s*\)\s*;?\s*(?:text\(\w+\)\s*;?\s*)?\Z")
_DRIVE = re.compile(r"/[A-Za-z]:")
_PATCH_TOOL = "apply_patch"
_PATCH_CALL = re.compile(r"\s*(?:const\s+[A-Za-z_]\w*\s*=\s*)?(?:await\s+)?tools\." + _PATCH_TOOL + r"\(\s*")
_PATCH_FILE = re.compile(r"\*\*\* (Add|Update|Delete) File: (\S.*)")
_MAX_PATCH_LINES = 5000


@dataclass(frozen=True)
class ExecCall:
    """The command text and folder of one exec_command call, as the JavaScript wrote them (escapes decoded)."""

    cmd: str
    workdir: str | None


class _NotPlain(Exception):
    """The input is not one plain exec_command call; raised inside the scanner and caught by parse_exec_input."""


def parse_exec_input(text) -> ExecCall | None:
    """The cmd and workdir of a plain `tools.exec_command({...})` input, or None for any other input. Nothing is run."""
    if not isinstance(text, str):
        return None
    start = _CALL_START.match(text)
    if start is None:
        return None
    try:
        values, end = _object(text, start.end())
    except _NotPlain:
        return None
    if _CALL_END.match(text, end) is None or "cmd" not in values:
        return None
    return ExecCall(values["cmd"], values.get("workdir"))


@dataclass(frozen=True)
class PatchFile:
    """One file a patch names: its action (Add, Update or Delete), its path, and the patch's own lines for it."""

    action: str
    path: str
    lines: tuple[str, ...]
    moved_to: str | None = None


def parse_patch(text) -> list[PatchFile] | None:
    """The files a plain `*** Begin Patch` ... `*** End Patch` text names, or None for any other text. Nothing is run.

    A line between the markers is a file header, a `*** Move to:` line, `@@` or a line of the hunk (a space, `+` or
    `-` first); anything else makes the whole text not a plain patch.
    """
    if not isinstance(text, str):
        return None
    lines = text.strip().split("\n")
    if len(lines) < 2 or lines[0].strip() != "*** Begin Patch" or lines[-1].strip() != "*** End Patch":
        return None
    files: list[PatchFile] = []
    current: tuple[str, str, list[str], str | None] | None = None

    def close() -> None:
        if current is not None:
            files.append(PatchFile(current[0], current[1], tuple(current[2]), current[3]))

    for line in lines[1:-1]:
        line = line.rstrip("\r")
        header = _PATCH_FILE.fullmatch(line)
        if header is not None:
            close()
            current = (header.group(1), header.group(2).strip(), [], None)
        elif current is None:
            return None
        elif line.startswith("*** Move to: ") and current[0] == "Update" and current[3] is None:
            current = (current[0], current[1], current[2], line[len("*** Move to: "):].strip())
        elif line == "*** End of File" or line.startswith("@@") or line == "" or line[0] in " +-":
            if len(current[2]) < _MAX_PATCH_LINES:
                current[2].append(line)
        else:
            return None
    close()
    return files or None


def parse_patch_call(text) -> list[PatchFile] | None:
    """The files of a plain `tools.apply_patch("<patch>")` exec input, or None for any other input."""
    if not isinstance(text, str):
        return None
    start = _PATCH_CALL.match(text)
    if start is None or text[start.end():start.end() + 1] not in ('"', "'"):
        return None
    try:
        patch, end = _string(text, start.end())
    except _NotPlain:
        return None
    if _CALL_END.match(text, end) is None:
        return None
    return parse_patch(patch)


def _skip(text: str, i: int) -> int:
    """The index of the first character at or after i that is not a space, tab or line break."""
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    return i


def _object(text: str, i: int) -> tuple[dict[str, str], int]:
    """The string values of a {key: "string", ...} literal that starts at i, and the index after its closing brace."""
    values: dict[str, str] = {}
    i = _skip(text, i)
    if text[i:i + 1] != "{":
        raise _NotPlain
    i = _skip(text, i + 1)
    if text[i:i + 1] == "}":
        return values, i + 1
    while True:
        i = _skip(text, i)
        if text[i:i + 1] in ('"', "'"):
            key, i = _string(text, i)
        else:
            match = _IDENT.match(text, i)
            if match is None:
                raise _NotPlain
            key, i = match.group(), match.end()
        if key not in _EXEC_KEYS or key in values:
            raise _NotPlain
        i = _skip(text, i)
        if text[i:i + 1] != ":":
            raise _NotPlain
        i = _skip(text, i + 1)
        if text[i:i + 1] not in ('"', "'"):
            raise _NotPlain
        values[key], i = _string(text, i)
        i = _skip(text, i)
        closer = text[i:i + 1]
        i += 1
        if closer == "}":
            return values, i
        if closer != ",":
            raise _NotPlain


def _string(text: str, i: int) -> tuple[str, int]:
    """The value of a quoted string literal that starts at i, and the index after its closing quote. Only the escapes
    in _ESCAPES are read; a template, a raw line break or any other escape is not plain."""
    quote = text[i]
    i += 1
    chars: list[str] = []
    while i < len(text):
        char = text[i]
        if char == quote:
            return "".join(chars), i + 1
        if char == "\\":
            escaped = text[i + 1:i + 2]
            if escaped not in _ESCAPES:
                raise _NotPlain
            chars.append(_ESCAPES[escaped])
            i += 2
            continue
        if char in "\r\n":
            raise _NotPlain
        chars.append(char)
        i += 1
    raise _NotPlain


@dataclass(frozen=True)
class _Who:
    """The ids and the actor every event of one read carries."""

    session_id: str
    agent_id: str
    parent_agent_id: str | None
    actor: Actor
    source_name: str


@dataclass(frozen=True)
class _Call:
    """An exec_command call still waiting for its CommandExecution result."""

    line: int
    at: str
    cmd: str
    workdir: str | None
    call_id: str | None
    name: str


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None) -> FileEvents:
    """The events of one Codex rollout file; session_dir is accepted for the reader keywords and unused."""
    result = read_jsonl(Path(os.fspath(source)), root=root)
    if result.refused is not None:
        return _refused(result)
    return _Reader(_Who(session_id, agent_id, parent_agent_id, actor, source_name)).run(result)


def _refused(result: ReadResult) -> FileEvents:
    """No events, one gap that says why the file was not read."""
    gap = Gap(NOT_READ, f"The Codex rollout was not read: {result.refused}.", ("every",), None, None)
    return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0, read=result)


def _key(value) -> str:
    """A type or name from a record as text; anything that is not text is shown as one fixed word."""
    return value if isinstance(value, str) else "<not text>"


def _stamp(row: dict) -> str:
    """The record's timestamp, or empty text when it has none."""
    stamp = row.get("timestamp")
    return stamp if isinstance(stamp, str) else ""


def _text(item: dict) -> str:
    """The text of a message item's content blocks, one block per line."""
    content = item.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(block["text"] for block in content
                     if isinstance(block, dict) and _key(block.get("type")).lower() == "text"
                     and isinstance(block.get("text"), str))


def _folder(value) -> str | None:
    """The folder a file:// URL names, as a path; other text is kept as written; None when there is none."""
    if not isinstance(value, str) or not value:
        return None
    if not value.startswith("file://"):
        return value
    rest = value[len("file://"):]
    host, slash, tail = rest.partition("/")
    if host not in ("", "localhost"):
        # file://server/share/dir: a network share, written as a UNC path (not a relative one)
        return "//" + unquote(rest)
    path = unquote(slash + tail)
    return path[1:] if _DRIVE.match(path) else path


def _cut(text: str) -> tuple[str, bool]:
    """The output kept whole, or its first and last part with a marker between them."""
    if len(text) <= 2 * _HALF:
        return text, False
    return text[:_HALF] + "\n[... cut ...]\n" + text[-_HALF:], True


class _Reader:
    """State for one pass over one rollout."""

    def __init__(self, who: _Who):
        """Hold the ids every event carries."""
        self.who = who
        self.found: list[tuple[int, Event]] = []
        self.waiting: dict[str, list[_Call]] = defaultdict(list)  # by command text, the oldest first
        self.unknown: Counter = Counter()
        self.version: str | None = None
        self.folder: str | None = None  # the session's own folder: where a command with no folder of its own ran
        self.history: str | None = None
        self.powershell: list[int] = []  # lines of the commands that ran in PowerShell and hold its syntax
        self.removed = 0

    def run(self, result: ReadResult) -> FileEvents:
        """Every record in order; a call still waiting at the end has no result, so its exit is unknown."""
        for record in result.records:
            self._line(record.line, record.data)
        for calls in self.waiting.values():
            for call in calls:
                self.found.append((call.line, self._shell(call, None)))
        return self._finish(result)

    def _line(self, number: int, row: dict) -> None:
        """One record, by its type: session facts, items, exec calls; known bookkeeping is ignored, the rest counted."""
        kind = _key(row.get("type"))
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        ptype = _key(payload.get("type"))
        if kind == "session_meta":
            if isinstance(payload.get("cli_version"), str):
                self.version = payload["cli_version"]
            if self.folder is None:
                self.folder = _folder(payload.get("cwd"))
            if isinstance(payload.get("history_mode"), str):
                self.history = payload["history_mode"].lower()
        elif kind == "event_msg":
            if ptype == "item_completed":
                self._item(number, row, payload.get("item"))
            elif ptype not in _IGNORED_EVENTS:
                self.unknown[f"event:{ptype}"] += 1
        elif kind == "response_item":
            if ptype == "custom_tool_call":
                self._tool_call(number, row, payload)
            elif ptype not in _IGNORED_RESPONSES:
                self.unknown[f"response:{ptype}"] += 1
        elif kind not in _IGNORED_TOP:
            self.unknown[f"line:{kind}"] += 1

    def _item(self, number: int, row: dict, item) -> None:
        """A completed item: a message becomes its text, a command its result, any other type is counted unknown."""
        if not isinstance(item, dict):
            self.unknown["item:not an object"] += 1
            return
        itype = _key(item.get("type"))
        kind = _ITEM_KINDS.get(itype)
        if kind is None:
            self.unknown[f"item:{itype}"] += 1
        elif kind is Kind.SHELL:
            self._command_result(number, row, item)
        elif kind is Kind.HUMAN:
            self._add(number, row, kind, {"text": _text(item), "typed": True})
        else:
            self._add(number, row, kind, {"text": _text(item)})

    def _tool_call(self, number: int, row: dict, payload: dict) -> None:
        """An exec call with a plain exec_command input waits for its result; a patch is the agent's edits; any other
        call is an unknown call."""
        name = _key(payload.get("name"))
        if name == _PATCH_TOOL:
            if self._edits(number, row, payload, parse_patch(payload.get("input"))):
                return
            self.unknown[f"tool:{name}"] += 1
            return
        if name != _EXEC_TOOL:
            self.unknown[f"tool:{name}"] += 1
            return
        call_id = payload.get("call_id") if isinstance(payload.get("call_id"), str) else None
        parsed = parse_exec_input(payload.get("input"))
        if parsed is None:
            if self._edits(number, row, payload, parse_patch_call(payload.get("input"))):
                return
            detail = {"tool": name, "output": "", "command": None}
            self._add(number, row, Kind.TOOL, detail, status=Status.NO_RESULT, tool_use_id=call_id, name=name)
            return
        self.waiting[parsed.cmd].append(_Call(number, _stamp(row), parsed.cmd, parsed.workdir, call_id, name))

    def _edits(self, number: int, row: dict, payload: dict, files: list[PatchFile] | None) -> bool:
        """One EDIT event per path a plain patch names, with no result (its output is not read); False when the input
        is not a plain patch, so the caller counts it as unknown."""
        if files is None:
            return False
        call_id = payload.get("call_id") if isinstance(payload.get("call_id"), str) else None
        for file in files:
            paths = [file.path] + ([file.moved_to] if file.moved_to else [])
            for path in paths:
                made = file.action == "Add" or path == file.moved_to
                detail = {"path": path, "tool": _PATCH_TOOL, "old": None, "new": None, "create": made,
                          "hunks": [{"old_start": None, "old_lines": None, "new_start": None, "new_lines": None,
                                     "lines": [x for x in file.lines if x[:1] in ("+", "-")]}],
                          "replace_all": False, "old_starts": [], "new_starts": []}
                self._add(number, row, Kind.EDIT, detail, status=Status.NO_RESULT, tool_use_id=call_id,
                          name=_PATCH_TOOL)
        return True

    def _command_result(self, number: int, row: dict, item: dict) -> None:
        """A CommandExecution belongs to the newest waiting call with the same command text: Codex runs exec calls one
        at a time, so a call with no result is left unmatched rather than paired with a later command's result."""
        argv = item.get("command")
        text = argv[-1] if isinstance(argv, list) and argv and isinstance(argv[-1], str) else None
        launcher = argv[0] if isinstance(argv, list) and len(argv) > 1 else None  # the shell that ran the text
        call = self._take(text)
        if call is None:
            self.unknown["result:CommandExecution without exec call"] += 1
            call = _Call(number, _stamp(row), text or "", None, None, "")
        self.found.append((call.line, self._shell(call, item, launcher)))

    def _take(self, text: str | None) -> _Call | None:
        """The newest waiting call whose command text is text, removed from the waiting list."""
        calls = self.waiting.get(text) if text is not None else None
        if not calls:
            return None
        call = calls.pop()
        if not calls:
            del self.waiting[text]
        return call

    def _shell(self, call: _Call, item: dict | None, launcher=None) -> Event:
        """A SHELL event: the exit code and folder from the result, never assumed; no result means unknown."""
        exit_code, folder, output, status = None, None, "", Status.NO_RESULT
        if item is not None:
            value = item.get("exit_code")
            exit_code = value if type(value) is int else None
            folder = _folder(item.get("cwd")) or self.folder
            output = item.get("aggregated_output") if isinstance(item.get("aggregated_output"), str) else ""
            if exit_code is not None:
                status = Status.COMPLETED if exit_code == 0 else Status.FAILED
            elif item.get("status") == "failed":
                status = Status.FAILED
        kept, cut = _cut(output)
        detail = {"command": call.cmd, "cwd": folder, "exit_code": exit_code, "output": kept, "background": False,
                  "background_task_id": None, "persisted_path": None, "full_output_available": False,
                  "exit_evidence": "numeric" if exit_code is not None else "none", "recorded_by_hook": False,
                  "shell": None, "command_read": True}
        written = file_write(call.cmd) if is_powershell_launcher(launcher) and exit_code == 0 else None
        if written is not None:  # one strict Set-Content/Add-Content write that exited 0: an edit of that path
            return self._event(call.line, call.at, Kind.EDIT, edit_detail(written[0], written[1], written[2]),
                               Status.NO_RESULT, Capture.FULL, call.call_id, call.name)
        if is_powershell_launcher(launcher):
            # the checker reads the text as a plain command; PowerShell syntax in it is not read
            detail["shell"] = "powershell"
            detail["command_read"] = not uses_powershell_syntax(call.cmd)
            if not detail["command_read"]:
                self.powershell.append(call.line)
        return self._event(call.line, call.at, Kind.SHELL, detail, status, Capture.TRUNCATED if cut else Capture.FULL,
                           call.call_id, call.name)

    def _add(self, number: int, row: dict, kind: Kind, detail: dict, *, status: Status = Status.COMPLETED,
             tool_use_id: str | None = None, name: str = "") -> None:
        """One event at this record."""
        self.found.append((number, self._event(number, _stamp(row), kind, detail, status, Capture.FULL, tool_use_id,
                                               name)))

    def _event(self, line: int, at: str, kind: Kind, detail: dict, status: Status, capture: Capture,
               tool_use_id: str | None, name: str) -> Event:
        """One Event with its text scrubbed; seq is numbered later by the timeline."""
        who = self.who
        return Event(-1, self._clean(at), kind, who.session_id, who.agent_id, who.parent_agent_id, who.actor,
                     Source(who.source_name, line), status, capture, self._clean(tool_use_id), self._clean(name),
                     self._clean(detail))

    def _clean(self, value):
        """Every string in value scrubbed of invisible characters, counting what was removed."""
        if isinstance(value, str):
            text, removed = scrub(value)
            self.removed += removed
            return text
        if isinstance(value, list):
            return [self._clean(v) for v in value]
        if isinstance(value, dict):
            return {k: self._clean(v) for k, v in value.items()}
        return value

    def _finish(self, result: ReadResult) -> FileEvents:
        """The events in line order, with a gap for the lines that were not read."""
        events = [event for _, event in sorted(self.found, key=lambda pair: pair[0])]
        gaps = []
        if result.unreadable_lines:
            many = len(result.unreadable_lines)
            gaps.append(Gap(UNREADABLE, f"{many} Codex rollout line{'s' if many != 1 else ''} could not be read and "
                                        f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
        if self.powershell:
            many = len(self.powershell)
            gaps.append(Gap(POWERSHELL, f"{many} Codex shell call{'s' if many != 1 else ''} ran in PowerShell with its "
                                        f"syntax, which is not read: the checker reads a command as a plain one, so "
                                        f"what such a call does beyond that is not seen; its recorded exit code is "
                                        f"kept (line{'s' if many != 1 else ''} "
                                        f"{', '.join(str(n) for n in sorted(self.powershell)[:20])}).",
                            ("every",), None, None))
        legacy = sorted(set(self.unknown) & _LEGACY_TYPES)
        if legacy or self.history not in (None, "paginated"):
            gaps.append(Gap(LEGACY, "This Codex rollout is in the Legacy shape, which is not read: its commands, their "
                                    "exit codes and its replies are not in the events.", ("every",), None, None))
        return FileEvents(events=events, version=self.version, gaps=gaps, unknown_types=dict(self.unknown),
                          invisible_removed=self.removed, read=result)
