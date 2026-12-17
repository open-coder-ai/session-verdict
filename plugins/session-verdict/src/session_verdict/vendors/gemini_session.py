"""Reader of a Gemini CLI session file: the messages of one chat recording, as the events a Claude Code transcript
gives.

built from vendor source google-gemini/gemini-cli@1ae374fd57f77d95d0860c506b7e0c235cc0e085, read 2026-12-13; not witnessed

No real Gemini CLI session was seen, so the shapes below are the source's, not a capture. The source files read are
packages/core/src/services/chatRecordingService.ts (how a session is written and loaded) and chatRecordingTypes.ts
(its records), packages/core/src/core/geminiChat.ts (recordCompletedToolCalls: what a finished tool call stores),
packages/core/src/tools/shell.ts (what the shell returns) and tools/definitions/base-declarations.ts (the tool names).

Where it is: the project's folder under the temp folder of the Gemini home, in chats/, named
session-<UTC minute>-<first 8 of the session id>.jsonl (a sub-agent's file is chats/<parent session id>/<its id>.jsonl). One JSON object per line: a metadata line (sessionId, projectHash,
startTime, ...), message lines (id, timestamp, type user|gemini|info|error|warning, content, and on a gemini message
toolCalls and tokens), and edit lines that Gemini CLI itself replays when it loads a session: {"$set": ...},
{"$patch": ...} (content, a tool call's result, removeIds, orderIds) and {"$rewindTo": id}. This reader replays them
the way the source's loader does, so a message written twice is the later one and a rewound message is gone.

What a tool call stores: id, name, args, status (scheduled, then success, error or cancelled), timestamp and result
(the function response parts). The shell's exit code is NOT stored: the tool puts it in a result field that
recordCompletedToolCalls drops, and it survives only as "Exit Code: N" in the output text. This reader never parses an
exit from text, so every shell command here has an unknown exit (exit_evidence "none"): a failed call (status error)
is FAILED, a cancelled one INTERRUPTED, and a successful one NO_RESULT, because Gemini CLI also reports `success` for
a command that exited non-zero. The folder is the call's dir_path, or None when it gave none.

Not read: thoughts, token counts, the summary, memory scratchpad, the legacy single-document .json sessions and the
checkpoint files (/chat save, docs/cli/checkpointing.md), whose layout was not read. A record of no known shape and a
message or tool of no known type are counted in unknown_types and kept as far as their kind allows, never dropped
silently; a line that is not a JSON object is reported as unreadable by its line number.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from ..model import Actor, Capture, Event, Gap, Kind, Source, Status
from ..readers import FileEvents
from ..records import read_jsonl
from ..text import scrub

_TABLE = json.loads(Path(__file__).resolve().parent.parent.joinpath("data", "gemini_tools.json")
                    .read_text(encoding="utf-8"))
_SHELL = frozenset(_TABLE["shell"])
_EDIT = frozenset(_TABLE["edit"])
_READ = frozenset(_TABLE["read"])
_WEB = frozenset(_TABLE["web"])
_TYPES = frozenset(_TABLE["message_types"])
_MARKERS = frozenset(_TABLE["marker_types"])
_STATUS = {name: Status(value) for name, value in _TABLE["status"].items()}
NOT_READ = "gemini_not_read"
UNREADABLE = "gemini_lines_unreadable"
EXIT_NOT_RECORDED = "gemini_exit_not_recorded"
EXIT_NOTE = "unknown - Gemini CLI does not record a shell command's exit status"
_HALF = 4000
_CUT_MARK = "\n...\n"
_EXIT_TEXT = ("Gemini CLI does not store a shell command's exit status in its session file (it appears only inside "
              "the output text, which is not parsed), so no command here has a known exit status.")


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor, source_name: str,
         session_dir=None, root=None) -> FileEvents:
    """The events of one Gemini CLI session file; session_dir is accepted for the reader keywords and unused."""
    result = read_jsonl(Path(source), root=root)
    if result.refused is not None:
        gap = Gap(NOT_READ, f"The Gemini session file was not read: {result.refused}.", ("every",), None, None)
        return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0, read=result)
    builder = _Builder(session_id, agent_id, parent_agent_id, actor, source_name)
    for record in result.records:
        builder.replay(record.line, record.data)
    events = builder.events()
    gaps = []
    if result.unreadable_lines:
        many = len(result.unreadable_lines)
        gaps.append(Gap(UNREADABLE, f"{many} Gemini session line{'s' if many != 1 else ''} could not be read and "
                                    f"{'were' if many != 1 else 'was'} not used.", ("every",), None, None))
    if any(e.kind is Kind.SHELL for e in events):
        gaps.append(Gap(EXIT_NOT_RECORDED, _EXIT_TEXT, (), None, None))
    return FileEvents(events=events, version=None, gaps=gaps, unknown_types=dict(builder.unknown),
                      invisible_removed=builder.removed, read=result)


def _cut(text: str) -> str:
    """Head and tail of long output, joined by an ellipsis line."""
    return text if len(text) <= 2 * _HALF else text[:_HALF] + _CUT_MARK + text[-_HALF:]


def _first_str(*values) -> str | None:
    return next((v for v in values if isinstance(v, str)), None)


def _text(content) -> str:
    """The text of a recorded content: a string, a part with text, or a list of those, joined by newlines."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return content["text"] if isinstance(content.get("text"), str) else ""
    if isinstance(content, list):
        return "\n".join(t for t in (_text(part) for part in content) if t)
    return ""


def _output(result) -> str:
    """The text of a tool call's function responses: response.output, or response.error."""
    parts = result if isinstance(result, list) else [result]
    texts = []
    for part in parts:
        response = part.get("functionResponse") if isinstance(part, dict) else None
        response = response.get("response") if isinstance(response, dict) else None
        if isinstance(response, dict):
            piece = _first_str(response.get("output"), response.get("error"))
            if piece:
                texts.append(piece)
    return "\n".join(texts)


class _Builder:
    """State for one replay of one session file."""

    def __init__(self, session_id, agent_id, parent_agent_id, actor, source_name):
        self.session_id, self.agent_id, self.parent_agent_id = session_id, agent_id, parent_agent_id
        self.actor, self.source_name = actor, source_name
        self.messages: dict[str, tuple[int, dict]] = {}
        self.unknown: Counter[str] = Counter()
        self.removed = 0

    def replay(self, line: int, record: dict) -> None:
        """Apply one line as the source's loader does: rewind, patch, message, metadata update, metadata."""
        if isinstance(record.get("$rewindTo"), str):
            self._rewind(record["$rewindTo"])
        elif isinstance(record.get("$patch"), dict):
            self._patch(record["$patch"])
        elif isinstance(record.get("id"), str):
            self.messages[record["id"]] = (line, record)
        elif isinstance(record.get("$set"), dict):
            if isinstance(record["$set"].get("messages"), list):
                self.messages.clear()
                self._legacy(line, record["$set"]["messages"])
        elif isinstance(record.get("sessionId"), str) and isinstance(record.get("projectHash"), str):
            self._legacy(line, record.get("messages"))
        else:
            self.unknown["(unrecognised record)"] += 1

    def _legacy(self, line: int, messages) -> None:
        for message in messages if isinstance(messages, list) else []:
            if isinstance(message, dict) and isinstance(message.get("id"), str) and "$patch" not in message:
                self.messages[message["id"]] = (line, message)

    def _rewind(self, message_id: str) -> None:
        """Drop that message and every one after it; every message when it is not there. The cost is the number of
        messages dropped, so a file of many rewinds is read in time that follows its size."""
        if message_id not in self.messages:
            self.messages.clear()
            return
        while True:
            dropped = next(reversed(self.messages))
            del self.messages[dropped]
            if dropped == message_id:
                return

    def _patch(self, patch: dict) -> None:
        if isinstance(patch.get("id"), str):
            self._apply(patch)
        for update in patch["updates"] if isinstance(patch.get("updates"), list) else []:
            if isinstance(update, dict) and isinstance(update.get("id"), str):
                self._apply(update)
        for removed in patch["removeIds"] if isinstance(patch.get("removeIds"), list) else []:
            if isinstance(removed, str):
                self.messages.pop(removed, None)
        if isinstance(patch.get("orderIds"), list):
            # each named message moves to the end, in the order the list first names it; the cost is the ids named,
            # not the size of the table, so a file of many patches is read in time that follows its size
            for named in dict.fromkeys(i for i in patch["orderIds"] if isinstance(i, str)):
                if named in self.messages:
                    self.messages[named] = self.messages.pop(named)

    def _apply(self, patch: dict) -> None:
        """A content patch and the result patches of a gemini message's tool calls."""
        held = self.messages.get(patch["id"])
        if held is None:
            return
        message = held[1]
        if "content" in patch:
            message["content"] = patch["content"]
        calls = message.get("toolCalls")
        if isinstance(patch.get("toolCalls"), list) and message.get("type") == "gemini" and isinstance(calls, list):
            for change in patch["toolCalls"]:
                match = next((c for c in calls if isinstance(c, dict) and isinstance(change, dict)
                              and c.get("id") == change.get("id")), None)
                if match is not None and "result" in change:
                    match["result"] = change["result"]

    def _clean(self, text: str) -> str:
        cleaned, dropped = scrub(text)
        self.removed += dropped
        return cleaned

    def _event(self, line: int, stamp, kind: Kind, detail: dict, *, status: Status = Status.COMPLETED,
               tool_id: str | None = None, name: str = "") -> Event:
        return Event(-1, self._clean(stamp) if isinstance(stamp, str) else "", kind, self.session_id, self.agent_id,
                     self.parent_agent_id, self.actor, Source(self.source_name, line), status, Capture.FULL,
                     self._clean(tool_id) if tool_id is not None else None, self._clean(name), detail)

    def events(self) -> list[Event]:
        """The events of the messages that are left after the replay, in their order."""
        out: list[Event] = []
        for line, message in self.messages.values():
            kind = message.get("type")
            if kind not in _TYPES:
                self.unknown[self._clean(kind) if isinstance(kind, str) else "(no type)"] += 1
                continue
            stamp = message.get("timestamp")
            text = self._clean(_text(message.get("content")))
            if kind == "user":
                if text.strip():
                    out.append(self._event(line, stamp, Kind.HUMAN, {"text": text, "typed": True}))
            elif kind in _MARKERS:
                out.append(self._event(line, stamp, Kind.MARKER, {"subtype": kind}))
            else:
                if text.strip():
                    out.append(self._event(line, stamp, Kind.TEXT, {"text": text}))
                for call in message["toolCalls"] if isinstance(message.get("toolCalls"), list) else []:
                    out.extend(self._call(line, call))
        return out

    def _call(self, line: int, call) -> list[Event]:
        """The events of one recorded tool call: SHELL, EDIT, READ, WEB or a plain TOOL."""
        if not isinstance(call, dict) or not isinstance(call.get("name"), str):
            self.unknown["(unrecognised tool call)"] += 1
            return []
        name, stamp, call_id = call["name"], call.get("timestamp"), call.get("id")
        call_id = call_id if isinstance(call_id, str) else None
        args = call["args"] if isinstance(call.get("args"), dict) else {}
        status_name = call.get("status")
        if not isinstance(status_name, str) or status_name not in _STATUS:
            self.unknown[f"tool status:{self._clean(status_name) if isinstance(status_name, str) else '(none)'}"] += 1
        status = _STATUS.get(status_name, Status.NO_RESULT)
        if name in _SHELL:
            return [self._shell(line, stamp, call_id, name, args, call, status)]
        if name in _EDIT:
            return [self._event(line, stamp, Kind.EDIT, self._edit(name, args), status=status, tool_id=call_id,
                                name=name)]
        if name in _READ:
            path = _first_str(*(args.get(k) for k in _TABLE["read_keys"])) or ""
            return [self._event(line, stamp, Kind.READ, {"path_or_pattern": self._clean(path)}, status=status,
                                tool_id=call_id, name=name)]
        if name in _WEB:
            target = _first_str(*(args.get(k) for k in _TABLE["web_keys"])) or ""
            return [self._event(line, stamp, Kind.WEB, {"url_or_query": self._clean(target)}, status=status,
                                tool_id=call_id, name=name)]
        self.unknown[f"tool:{self._clean(name)}"] += 1
        return [self._event(line, stamp, Kind.TOOL, {"input_keys": sorted(self._clean(str(k)) for k in args),
                                                     "read_only_hint": None}, status=status, tool_id=call_id,
                            name=name)]

    def _edit(self, name: str, args: dict) -> dict:
        """EDIT detail with the keys the Claude Code reader gives an edit; the record holds no hunks."""
        path = self._clean(_first_str(args.get("file_path")) or "")
        if name == "write_file":
            old, new = None, _first_str(args.get("content"))
            create = False
        else:
            old, new = _first_str(args.get("old_string")), _first_str(args.get("new_string"))
            create = old == ""
        old, new = (self._clean(x) if x is not None else None for x in (old, new))
        return {"path": path, "tool": name, "old": old, "new": new, "create": create, "hunks": None,
                "replace_all": args.get("allow_multiple") is True,
                "old_starts": [] if old is None else [old.split("\n")[0]],
                "new_starts": [] if new is None else [new.split("\n")[0]]}

    def _shell(self, line: int, stamp, call_id, name: str, args: dict, call: dict, status: Status) -> Event:
        """A SHELL event with no exit code: it is never read from the output text."""
        if status is Status.COMPLETED:
            status = Status.NO_RESULT  # `success` is also what a command that exited non-zero is recorded as
        folder = _first_str(args.get("dir_path"))
        detail = {"command": self._clean(_first_str(args.get("command")) or ""),
                  "cwd": self._clean(folder) if folder else None, "exit_code": None,
                  "output": _cut(self._clean(_output(call.get("result")))),
                  "background": args.get("is_background") is True,
                  "background_task_id": None, "persisted_path": None, "full_output_available": False,
                  "exit_evidence": "none", "exit_note": EXIT_NOTE}
        return self._event(line, stamp, Kind.SHELL, detail, status=status, tool_id=call_id, name=name)
