"""Read a GitHub Copilot agent session log (events.jsonl) into the FileEvents that the Claude Code reader returns.

One line is one JSON event: `type`, `data`, `id`, `timestamp`, `parentId`. A `tool.execution_start` and the
`tool.execution_complete` with the same `toolCallId` are one call. A shell call's exit code is the agent's own number,
`shellExecution.exitCode`, and is never read from the output text. Copilot's `success` flag is true even for a non-zero
exit, so it is not used. An `apply_patch` call that reported success is one edit per file the patch names; a failed one
is a failed edit; one whose completed call lists other files than the patch is not read. Any other edit call (another shape of arguments, no result, `create`, `edit`, `str_replace_editor`)
is not read and is named in a gap. Nothing in the file is run. A line that is not a whole event is reported as a gap, not raised.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..model import Actor, Capture, Event, Gap, Kind, Source, Status
from ..readers import FileEvents
from ..records import RawRecord, ReadResult, read_jsonl
from ..text import plain, scrub
from .patch import PATCH_TOOL, PatchFile, parse_patch, patch_edits
from .powershell import edit_detail, file_write, uses_powershell_syntax, without_reads

_DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "copilot_events.json"
_DATA = json.loads(_DATA_FILE.read_text(encoding="utf-8"))
# events that are not claims or commands: read as nothing, and not counted as unknown
_IGNORED_TYPES = frozenset(_DATA["ignored_types"])
_IGNORED_PREFIXES = tuple(_DATA["ignored_prefixes"])
_PATCH_KEYS = tuple(_DATA["patch_keys"])
_EDIT_TOOLS = frozenset(_DATA["edit_tools_not_read"])
# the `source` of a user.message the program or an agent wrote; the person's own message has no source and no agentId
_PROGRAM_SOURCES = frozenset(_DATA["program_sources"])
_PROGRAM_PREFIXES = tuple(_DATA["program_source_prefixes"])
_DRIVE = re.compile(r"[A-Za-z]:")
_SHELL_TOOL = "powershell"  # file writes are made inside PowerShell, so they arrive as shell commands
_BASH_TOOL = "bash"  # the shell tool outside Windows: its command is read as it is
_VIEW_TOOL = "view"
_GUARD = "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"
_HALF = 4000
_CUT_MARK = "\n...\n"
_LISTED = 20  # line numbers quoted in one gap

NOT_READ = "copilot_not_read"
UNREADABLE = "copilot_lines_unreadable"
ORPHAN = "copilot_unmatched_result"
NOTE_COMPOUND = "unknown — compound command"
NOTE_NO_EXIT = "unknown — no exit code"
NOTE_NO_RESULT = "unknown — no result"
POWERSHELL = "copilot_powershell_not_read"
EDIT_NOT_READ = "copilot_edit_tool_not_read"
UNKNOWN_SOURCE = "copilot_message_source_unknown"


@dataclass
class _Call:
    """One tool call: its start line, and its complete line once one arrives with the same toolCallId."""

    start: RawRecord
    tool_id: str
    name: str
    arguments: object  # any JSON value
    end: RawRecord | None = None
    body: dict = field(default_factory=dict)


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None, max_records: int | None = None) -> FileEvents:
    """The events of one Copilot events.jsonl; session_dir is accepted for the reader keywords and not used."""
    result = read_jsonl(Path(os.fspath(source)), root=root, max_records=max_records)
    if result.refused is not None:
        gap = Gap(NOT_READ, plain(scrub(f"The Copilot events file was not read: {result.refused}.")[0]),
                  ("every",), None, None)
        return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0, read=result)
    return _Reader(session_id, agent_id, parent_agent_id, actor, source_name).run(result)


def _placed(path: str, cwd: str | None) -> str | None:
    """A path made absolute and comparable (one separator, no `..`; a drive path without case); None for a relative
    path with no folder to put it under."""
    path = path.replace("\\", "/")
    if not (path.startswith("/") or _DRIVE.match(path)):
        if cwd is None:
            return None
        path = cwd.replace("\\", "/").rstrip("/") + "/" + path
    path = posixpath.normpath(path)
    return path.casefold() if _DRIVE.match(path) else path


def _same_files(files: list[PatchFile], edits, cwd: str | None) -> bool:
    """Whether the `fileEdits` a completed call lists name exactly the files its patch names."""
    if not isinstance(edits, list) or not all(isinstance(e, dict) and isinstance(e.get("path"), str) for e in edits):
        return False
    named = {_placed(path, cwd) for file in files for path in (file.path, file.moved_to) if path}
    return None not in named and named == {_placed(e["path"], cwd) for e in edits}


def _sub_agent(record: RawRecord) -> str | None:
    """The sub-agent an event belongs to: its top-level `agentId`, or the older `data.parentToolCallId`; None for the
    main agent."""
    body = record.data.get("data")
    for value in (record.data.get("agentId"), body.get("parentToolCallId") if isinstance(body, dict) else None):
        if isinstance(value, str) and value:
            return value
    return None


def _ignored(kind: str) -> bool:
    """Whether an event type is known and carries nothing the checker judges."""
    return kind in _IGNORED_TYPES or kind.startswith(_IGNORED_PREFIXES)


def _compound(command: str) -> bool:
    """Whether a ';' chain may have hidden a failure. The guard stops a chain at its first failing command, so a
    recorded 0 is trustworthy only when each command before a ';' is followed by the guard; the guard's own ';' needs
    none. A ';' inside a string counts too, which only makes the answer more cautious."""
    parts = [" ".join(part.split()) for part in command.split(";")]
    return len(parts) > 1 and any(parts[i] != _GUARD and parts[i + 1] != _GUARD for i in range(len(parts) - 1))


def _cut(text: str) -> tuple[str, bool]:
    """Head and tail of long output with a marker between them, and whether anything was cut."""
    if len(text) <= 2 * _HALF:
        return text, False
    return text[:_HALF] + _CUT_MARK + text[-_HALF:], True


def _listed(what: str, lines: list[int]) -> str:
    """A gap sentence that names the line numbers, the first few and a count of the rest."""
    shown = ", ".join(str(n) for n in sorted(lines)[:_LISTED])
    more = f" and {len(lines) - _LISTED} more" if len(lines) > _LISTED else ""
    return f"{len(lines)} {what} (line{'s' if len(lines) != 1 else ''} {shown}{more})."


class _Reader:
    """State for one pass over one events file."""

    def __init__(self, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str):
        """Hold the ids every event carries."""
        self.session_id = session_id
        self.agent_id = agent_id
        self.parent_agent_id = parent_agent_id
        self.actor = actor
        self.source_name = source_name
        self.cwd: str | None = None
        self.order: list[Event | _Call] = []  # file order; a call is built once the whole file is read
        self.waiting: dict[str, _Call] = {}
        self.unknown: Counter[str] = Counter()
        self.removed = 0
        self.bad: list[int] = []
        self.orphans: list[int] = []
        self.powershell: list[int] = []
        self.unread_edits: list[tuple[str, int]] = []  # (tool, line) of the edit calls that are not read
        self.disagreed: list[int] = []  # lines of the patches whose completed call names other files
        self.unknown_sources: list[int] = []  # lines of the messages whose source is not one this reader knows
        self.spawns: dict[str, str] = {}  # the toolCallId of a `task` call to the sub-agent it started
        self.parents: dict[str, str] = {}  # a sub-agent to the agent that started it

    def run(self, result: ReadResult) -> FileEvents:
        """Walk the records once, then build the calls and the gaps."""
        self.bad.extend(result.unreadable_lines)
        self.bad.extend(result.oversize_lines)
        self._tree(result)
        for record in result.records:
            kind, body = record.data.get("type"), record.data.get("data")
            if not isinstance(kind, str) or not isinstance(body, dict):
                self.bad.append(record.line)
                continue
            self._line(record, kind, body)
        events = []
        for item in self.order:
            events.extend(self._call_events(item) if isinstance(item, _Call) else [item])
        gaps = []
        if self.bad:
            gaps.append(Gap(UNREADABLE, plain(scrub(_listed("lines were not whole events and were not used",
                                                            self.bad))[0]), ("every",), None, None))
        if self.orphans:
            gaps.append(Gap(ORPHAN, plain(scrub(_listed("tool results have no call before them and were not used",
                                                        self.orphans))[0]), ("every",), None, None))
        if self.powershell:
            gaps.append(Gap(POWERSHELL, plain(scrub(_listed(
                "Copilot shell calls use PowerShell syntax, which is not read: the checker reads a shell call as a "
                "plain command, so what such a call does beyond that is not seen; its recorded exit code is kept",
                self.powershell))[0]), ("every",), None, None))
        if self.unread_edits:
            names = ", ".join(f"`{name}`" for name in sorted({name for name, _ in self.unread_edits}))
            # the names are from the data file's fixed list, so the text holds nothing from the record
            gaps.append(Gap(EDIT_NOT_READ, _listed(
                f"Copilot edit calls were not read ({names}), so their changes are unknown",
                [line for _, line in self.unread_edits]), (), None, None))
        if self.unknown_sources:
            gaps.append(Gap(UNKNOWN_SOURCE, _listed(
                "messages have an unknown source, so they were not read as your words",
                self.unknown_sources), (), None, None))
        if self.disagreed:
            gaps.append(Gap(EDIT_NOT_READ, _listed(
                "`apply_patch` calls name different files than their results, so neither was used",
                self.disagreed), (), None, None))
        return FileEvents(events=events, version=None, gaps=gaps, unknown_types=dict(self.unknown),
                          invisible_removed=self.removed, read=result)

    def _tree(self, result: ReadResult) -> None:
        """Who started each sub-agent: its `subagent.started` names the parent's `task` call."""
        callers = {}
        for record in result.records:
            kind, body = record.data.get("type"), record.data.get("data")
            tool_id = body.get("toolCallId") if isinstance(body, dict) else None
            if not isinstance(tool_id, str):
                continue
            if kind == "tool.execution_start":
                callers[tool_id] = _sub_agent(record)
            elif kind == "subagent.started" and _sub_agent(record) is not None:
                self.spawns[tool_id] = _sub_agent(record)
        for tool_id, agent in self.spawns.items():
            if callers.get(tool_id) is not None:
                self.parents[agent] = callers[tool_id]

    def _clean(self, value: str) -> str:
        """The text with invisible characters removed, the number removed counted."""
        text, removed = scrub(value)
        self.removed += removed
        return text

    def _line(self, record: RawRecord, kind: str, body: dict) -> None:
        """Route one event by its type; an unknown type is counted, never judged."""
        if kind == "session.start":
            context = body.get("context")
            cwd = context.get("cwd") if isinstance(context, dict) else None
            if self.cwd is None and isinstance(cwd, str):
                self.cwd = self._clean(cwd)
        elif kind == "user.message":
            self._prompt(record, body)
        elif kind == "assistant.message":
            self._text(record, Kind.TEXT, body, {})
        elif kind == "tool.execution_start":
            self._start(record, body)
        elif kind == "tool.execution_complete":
            self._complete(record, body)
        elif not _ignored(kind):
            self.unknown[self._clean(kind)] += 1

    def _prompt(self, record: RawRecord, body: dict) -> None:
        """A message is the person's words only with no source and no agent; a source not known is named in a gap."""
        source = body.get("source")
        if source is None:
            if _sub_agent(record) is None:
                self._text(record, Kind.HUMAN, body, {"typed": True})
        elif not (isinstance(source, str) and (source in _PROGRAM_SOURCES or source.startswith(_PROGRAM_PREFIXES))):
            self.unknown_sources.append(record.line)

    def _text(self, record: RawRecord, kind: Kind, body: dict, extra: dict) -> None:
        """A person's or the agent's text; an empty message (the agent's turn before a tool call) is not an event."""
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            return
        self.order.append(self._event(record, record.line, kind, {"text": self._clean(content), **extra},
                                      Status.COMPLETED))

    def _start(self, record: RawRecord, body: dict) -> None:
        """Open a call under its toolCallId; a second start with the same id leaves the first with no result."""
        tool_id = body.get("toolCallId")
        if not isinstance(tool_id, str):
            self.bad.append(record.line)
            return
        name = body.get("toolName") if isinstance(body.get("toolName"), str) else ""
        arguments = body.get("arguments")
        call = _Call(record, self._clean(tool_id), self._clean(name), arguments)
        self.waiting[tool_id] = call
        self.order.append(call)

    def _complete(self, record: RawRecord, body: dict) -> None:
        """Close the call with the same toolCallId; a result with no call before it is not used."""
        tool_id = body.get("toolCallId")
        if not isinstance(tool_id, str):
            self.bad.append(record.line)
            return
        call = self.waiting.pop(tool_id, None)
        if call is None:
            self.orphans.append(record.line)
            return
        call.end, call.body = record, body

    def _patch(self, arguments) -> list[PatchFile] | None:
        """The files of an apply_patch call: the arguments are the patch text, or an object with exactly one of the
        keys in the data file holding it. None for every other shape."""
        if isinstance(arguments, dict):
            texts = [arguments[key] for key in _PATCH_KEYS if isinstance(arguments.get(key), str)]
            arguments = texts[0] if len(texts) == 1 else None
        return parse_patch(self._clean(arguments)) if isinstance(arguments, str) else None

    def _call_events(self, call: _Call) -> list[Event]:
        """The events of one call: one edit per file of a finished patch, else the call's own event."""
        success = call.body.get("success")
        files = self._patch(call.arguments) if call.name == PATCH_TOOL else None
        if files is None or type(success) is not bool:
            event = self._call_event(call)
            if call.name in _EDIT_TOOLS:
                self.unread_edits.append((call.name, event.source.line))
            return [event]
        if success and "fileEdits" in call.body and not _same_files(files, call.body["fileEdits"], self.cwd):
            self.disagreed.append(call.end.line)
            return [self._call_event(call)]
        status = Status.COMPLETED if success else Status.FAILED
        return [self._event(call.start, call.end.line, Kind.EDIT, detail, status, tool_id=call.tool_id, name=call.name)
                for detail in patch_edits(files)]

    def _call_event(self, call: _Call) -> Event:
        """The event of one call: a shell command, a file view, or any other tool."""
        arguments = call.arguments if isinstance(call.arguments, dict) else {}
        result = call.body.get("result") if isinstance(call.body.get("result"), dict) else None
        output = result.get("content") if result is not None and isinstance(result.get("content"), str) else ""
        output, cut = _cut(self._clean(output))
        capture = Capture.TRUNCATED if cut else Capture.FULL
        line = call.end.line if call.end is not None else call.start.line
        status = Status.COMPLETED if call.end is not None else Status.NO_RESULT
        if call.name in (_SHELL_TOOL, _BASH_TOOL):
            powershell = call.name == _SHELL_TOOL
            command = arguments.get("command") if isinstance(arguments.get("command"), str) else ""
            code, note, status = _exit(call, command)
            written = file_write(command) if powershell and code == 0 else None
            if written is not None:  # one strict Set-Content/Add-Content write that exited 0: an edit of that path
                return self._event(call.start, line, Kind.EDIT, edit_detail(self._clean(written[0]), written[1],
                                   [self._clean(x) for x in written[2]]), Status.NO_RESULT, tool_id=call.tool_id,
                                   name=call.name)
            read_as = without_reads(command) if powershell else None
            not_read = powershell and read_as is None and uses_powershell_syntax(command)
            if not_read:
                self.powershell.append(line)
            detail = {"command": self._clean(command), "cwd": self.cwd, "exit_code": code, "output": output,
                      "background": False, "background_task_id": None, "persisted_path": None,
                      "full_output_available": False, "exit_evidence": "numeric" if code is not None else "none",
                      "exit_note": note, "shell": call.name, "command_read": not not_read}
            if read_as is not None:
                detail["command"], detail["as_written"] = self._clean(read_as), detail["command"]
            kind = Kind.SHELL
        elif call.name == _VIEW_TOOL:
            path = arguments.get("path") if isinstance(arguments.get("path"), str) else ""
            detail, kind = {"path_or_pattern": self._clean(path)}, Kind.READ
        elif call.tool_id in self.spawns:
            detail, kind = {"agent_id": self._clean(self.spawns[call.tool_id])}, Kind.SPAWN
        else:
            detail, kind = {"input_keys": sorted(self._clean(str(k)) for k in arguments)}, Kind.TOOL
        return self._event(call.start, line, kind, detail, status, capture=capture, tool_id=call.tool_id,
                           name=call.name)

    def _event(self, record: RawRecord, line: int, kind: Kind, detail: dict, status: Status, *,
               capture: Capture = Capture.FULL, tool_id: str | None = None, name: str = "") -> Event:
        """One event at line; its timestamp and agent are the record's own. seq is numbered later by the timeline."""
        stamp = record.data.get("timestamp")
        agent, parent, actor = self.agent_id, self.parent_agent_id, self.actor
        sub = _sub_agent(record)
        if sub is not None:
            parent = self._clean(self.parents[sub]) if sub in self.parents else self.agent_id
            agent, actor = self._clean(sub), Actor.SUBAGENT
        return Event(-1, self._clean(stamp) if isinstance(stamp, str) else "", kind, self.session_id, agent,
                     parent, actor, Source(self.source_name, line), status, capture, tool_id,
                     name, detail)


def _exit(call: _Call, command: str) -> tuple[int | None, str | None, Status]:
    """The exit code the call has, its note when it is unknown, and its status. Never read from the output text."""
    if call.end is None:
        return None, NOTE_NO_RESULT, Status.NO_RESULT
    shell = call.body.get("shellExecution")
    code = shell.get("exitCode") if isinstance(shell, dict) else None
    if type(code) is not int:
        return None, NOTE_NO_EXIT, Status.NO_RESULT
    if code == 0 and _compound(command):
        return None, NOTE_COMPOUND, Status.NO_RESULT
    return code, None, Status.COMPLETED if code == 0 else Status.FAILED
