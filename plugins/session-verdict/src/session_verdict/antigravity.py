"""Read one Antigravity conversation transcript into the FileEvents that the transcript readers return.

A transcript is one step per line: {step_index, source, type, status, created_at, ...}. A PLANNER_RESPONSE carries
tool_calls [{name, args}] or content. A GENERIC step is the result of a call, paired to the calls of the planner step
before it by order, because the transcript has no call id. A background command's step is RUNNING and names a task id;
its result comes later as a SYSTEM_MESSAGE that names the same id, and is paired by that id. Two shapes are read: args
values that are JSON-encoded strings (transcript.jsonl) and native values (transcript_full.jsonl). The tool and step
tables and the exit-code text are in data/antigravity_steps.json. The exit code comes from the "Command exited with code
N." text and is never assumed: a call whose result names no code, or has no result, is "unknown" and NO_RESULT. A line
that is not a whole step is counted and reported, never raised on.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .model import Actor, Capture, Event, Gap, Kind, Source, Status
from .readers import FileEvents
from .records import RawRecord, ReadResult, read_jsonl
from .text import scrub

_DATA = json.loads((Path(__file__).with_name("data") / "antigravity_steps.json").read_text(encoding="utf-8"))
_TOOLS = _DATA["tools"]
_STEPS = _DATA["steps"]
# the exit line and the background-start line are lines of their own in the tool's fixed header: a pattern that matched
# anywhere in a line would take them from the command's own text (a task description that ends in the exit sentence)
_EXIT = re.compile("^" + _DATA["patterns"]["exit_code"] + "[ \t\r]*$", re.MULTILINE)
_START = re.compile("^" + _DATA["patterns"]["background_start"] + "[ \t\r]*$", re.MULTILINE)
_FINISH = re.compile(_DATA["patterns"]["background_finish"])
_KIND = {"shell": Kind.SHELL, "edit": Kind.EDIT, "read": Kind.READ}
UNREADABLE = "antigravity_lines_unreadable"
UNPAIRED = "antigravity_unpaired_calls"
NOT_READ = "antigravity_not_read"
UNKNOWN_EXIT = "unknown"
DERIVED_EXIT = "derived"  # the number is read from the result's text, which holds no typed exit field
_OUTPUT_MARKS = ("\nCommand output:", "\nTask Description:")  # where the tool's lines end and the command's text begins


@dataclass
class _Text:
    """A text step: the user's input, a result, or a system message, with where it was read."""

    text: str
    line: int
    at: str


@dataclass
class _Call:
    """One tool call of a planner step, with the result step that pairs to it (None when none has come)."""

    name: str
    args: dict
    line: int
    at: str
    spec: dict | None
    result: _Text | None = None
    background_id: str | None = None
    finish: _Text | None = None


@dataclass
class _Note:
    """A text event: the user's input, or the final planner content; kind None once it is counted as unknown."""

    kind: Kind | None
    text: str
    line: int
    at: str


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None) -> FileEvents:
    """The events of one Antigravity transcript; session_dir is accepted for the reader keywords and unused."""
    found = read_jsonl(Path(os.fspath(source)), root=root)
    if found.refused is not None:
        gap = Gap(NOT_READ, f"The Antigravity transcript was not read: {found.refused}.", ("every",), None, None)
        return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0, read=found)
    return _Pass(session_id, agent_id, parent_agent_id, actor, source_name).run(found)


def _head(text: str) -> str:
    """A result's own lines: what comes before the command's output or its task description, which are the command's
    text and not the tool's."""
    for mark in _OUTPUT_MARKS:
        text = text.partition(mark)[0]
    return text


def _arg(value):
    """A value as the transcript means it: a JSON-encoded string is decoded, any other value is kept as it is."""
    if isinstance(value, str) and len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            decoded = json.loads(value)
        except ValueError:
            return value
        if isinstance(decoded, str):
            return decoded
    return value


def _whole(step: dict) -> bool:
    """Whether a parsed line has the fields of a step, with the types the reader uses; anything else is unreadable."""
    if type(step.get("step_index")) is not int:
        return False
    if not all(isinstance(step.get(key), str) for key in ("type", "status", "created_at")):
        return False
    role = _STEPS.get(step["type"])
    content = step.get("content")
    if role in ("human", "result", "system") and not isinstance(content, str):
        return False
    if content is not None and not isinstance(content, str):
        return False
    calls = step.get("tool_calls")
    if calls is None:
        return True
    return isinstance(calls, list) and all(
        isinstance(call, dict) and isinstance(call.get("name"), str) and isinstance(call.get("args"), dict)
        for call in calls)


def _first_line(text: str | None) -> list[str]:
    """The first line of a text as a one-item list, or none for no text."""
    return [text.split("\n")[0]] if text else []


class _Pass:
    """State for one pass over one transcript."""

    def __init__(self, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str):
        """Hold the ids every event carries."""
        self.session_id = session_id
        self.agent_id = agent_id
        self.parent_agent_id = parent_agent_id
        self.actor = actor
        self.source_name = source_name
        self.items: list[_Call | _Note] = []
        self.calls: list[_Call] = []
        self.waiting: list[_Call] = []  # calls of the latest planner step whose result has not come, in order
        self.background: dict[str, _Call] = {}
        self.texts: list[_Note] = []  # planner content with no tool call; only the last one is the final reply
        self.unknown: Counter[str] = Counter()
        self.removed = 0

    def run(self, found: ReadResult) -> FileEvents:
        """Read the steps in file order, then decide the final reply and the gaps."""
        bad = list(found.unreadable_lines) + list(found.oversize_lines)
        for record in found.records:
            if not _whole(record.data):
                bad.append(record.line)
                continue
            role = _STEPS.get(record.data["type"])
            if role == "human":
                self._human(record)
            elif role == "planner":
                self._planner(record)
            elif role == "result":
                self._result(record)
            elif role == "system":
                self._system(record)
            else:
                self.unknown[self._clean(record.data["type"])] += 1
        for note in self.texts[:-1]:
            note.kind = None
            self.unknown["PLANNER_RESPONSE text"] += 1
        return FileEvents(events=self._events(), version=None, gaps=self._gaps(sorted(bad)),
                          unknown_types=dict(self.unknown), invisible_removed=self.removed, read=found)

    def _clean(self, value):
        """A value with invisible characters dropped from its text, counting what was removed."""
        if isinstance(value, str):
            text, removed = scrub(value)
            self.removed += removed
            return text
        return value

    def _human(self, record: RawRecord) -> None:
        """The user's input is the session's text (a typed prompt)."""
        text = self._clean(record.data["content"])
        self.items.append(_Note(Kind.HUMAN, text, record.line, self._clean(record.data["created_at"])))

    def _planner(self, record: RawRecord) -> None:
        """A planner step's calls start a new slot list; text with no call is the reply, or unknown if not last."""
        data = record.data
        self.waiting = []  # the calls of the step before get no result from here on
        calls = data.get("tool_calls")
        at = self._clean(data["created_at"])
        if calls:
            for call in calls:
                name = self._clean(call["name"])
                args = {key: self._clean(_arg(value)) for key, value in call["args"].items()}
                spec = _TOOLS.get(name)
                item = _Call(name, args, record.line, at, spec)
                if spec is None:
                    self.unknown[f"tool {name}"] += 1
                self.items.append(item)
                self.calls.append(item)
                self.waiting.append(item)
            return
        text = data.get("content")
        if isinstance(text, str) and text.strip():
            note = _Note(Kind.TEXT, self._clean(text), record.line, at)
            self.items.append(note)
            self.texts.append(note)

    def _result(self, record: RawRecord) -> None:
        """A GENERIC step is the next waiting call's result; a RUNNING one starts a background task by its id."""
        text = self._clean(record.data["content"])
        at = self._clean(record.data["created_at"])
        if not self.waiting:
            self.unknown["GENERIC"] += 1
            return
        call = self.waiting.pop(0)
        head = _head(text)
        # a result that names an exit code is a finished call; a background start names none, and its line is among
        # the tool's own lines, so a command's output that prints one decides nothing
        started = None if _EXIT.search(head) else _START.search(head)
        if started:
            call.background_id = self._clean(started.group(1))
            self.background[call.background_id] = call
        else:
            call.result = _Text(text, record.line, at)

    def _system(self, record: RawRecord) -> None:
        """A SYSTEM_MESSAGE that names a waiting background task is that task's result; any other is unknown."""
        text = self._clean(record.data["content"])
        match = _FINISH.search(text)
        call = self.background.get(self._clean(match.group(1))) if match else None
        if call is None or call.finish is not None:
            self.unknown["SYSTEM_MESSAGE"] += 1
            return
        call.finish = _Text(text, record.line, self._clean(record.data["created_at"]))

    def _events(self) -> list[Event]:
        """The events in file order: the user's input, each call's event, then the final reply."""
        out: list[Event] = []
        for item in self.items:
            if isinstance(item, _Note):
                if item.kind is not None:
                    out.append(self._note_event(item))
            else:
                out.extend(self._call_events(item))
        return out

    def _note_event(self, note: _Note) -> Event:
        """A HUMAN or TEXT event with the text it holds."""
        detail = {"text": note.text, "typed": True} if note.kind is Kind.HUMAN else {"text": note.text}
        return self._event(note.kind, note.at, note.line, Status.COMPLETED, "", detail)

    def _call_events(self, call: _Call) -> list[Event]:
        """The event of one call, or none when the tool is not named in the table (it was counted as unknown)."""
        if call.spec is None:
            return []
        ended = call.finish if call.background_id is not None else call.result
        at, line = (ended.at, ended.line) if ended is not None else (call.at, call.line)
        kind = _KIND[call.spec["kind"]]
        if kind is Kind.SHELL:
            return [self._shell_event(call, ended, at, line)]
        status = Status.COMPLETED if ended is not None else Status.NO_RESULT
        if kind is Kind.EDIT:
            path = self._input(call, "path")
            old, new = self._input(call, "old"), self._input(call, "new")
            detail = {"path": path, "tool": call.name, "old": old, "new": new, "create": call.spec["create"],
                      "hunks": None, "replace_all": False, "old_starts": _first_line(old),
                      "new_starts": _first_line(new)}
            return [self._event(Kind.EDIT, at, line, status, call.name, detail)]
        detail = {"path_or_pattern": self._input(call, "path") or ""}
        return [self._event(Kind.READ, at, line, status, call.name, detail)]

    def _shell_event(self, call: _Call, ended: _Text | None, at: str, line: int) -> Event:
        """A command's event: the exit code from its result text, or unknown with NO_RESULT when none is named."""
        text = ended.text if ended is not None else None
        number = None
        if text is not None:
            named = _EXIT.search(_head(text))
            number = int(named.group(1)) if named else None
        if number is None:
            status, evidence = Status.NO_RESULT, UNKNOWN_EXIT
        else:
            status, evidence = (Status.COMPLETED if number == 0 else Status.FAILED), DERIVED_EXIT
        detail = {"command": self._input(call, "command") or "", "cwd": None, "exit_code": number,
                  "output": text or "", "background": call.background_id is not None,
                  "background_task_id": call.background_id, "persisted_path": None, "full_output_available": False,
                  "exit_evidence": evidence}
        return self._event(Kind.SHELL, at, line, status, call.name, detail)

    def _input(self, call: _Call, key: str):
        """The call's argument that the table names for key, or None when the call does not hold it."""
        spec = call.spec or {}
        field = spec.get("input", {}).get(key)
        if field is None:
            return None
        value = call.args.get(field)
        return value if isinstance(value, str) else None

    def _event(self, kind: Kind, at: str, line: int, status: Status, name: str, detail: dict) -> Event:
        """One event at the line that judges it; seq is numbered later by the timeline."""
        return Event(-1, at, kind, self.session_id, self.agent_id, self.parent_agent_id, self.actor,
                     Source(self.source_name, line), status, Capture.FULL, None, name, detail)

    def _gaps(self, bad: list[int]) -> list[Gap]:
        """A gap for the lines that were not read and one for the calls that never got a result."""
        gaps: list[Gap] = []
        if bad:
            many = len(bad)
            gaps.append(Gap(UNREADABLE, f"{many} line{'s' if many != 1 else ''} could not be read as a step and "
                                        f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
        missing = sum(1 for call in self.calls if call.spec is not None
                      and (call.result is None and call.finish is None))
        if missing:
            gaps.append(Gap(UNPAIRED, f"{missing} tool call{'s' if missing != 1 else ''} had no result in the "
                                      f"transcript; the exit code of {'each' if missing != 1 else 'it'} is unknown.",
                            ("every",), None, None))
        return gaps
