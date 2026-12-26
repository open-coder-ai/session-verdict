"""Read one Claude Code transcript file into events: calls paired with results, reports, markers and gaps."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .model import Actor, Capture, Event, Gap, Kind, Source, Status
from .records import RawRecord, ReadResult, read_jsonl
from .text import plain, redact, scrub, untrusted
from .vendors.powershell import changes_nothing, plain_test

_DATA = Path(__file__).with_name("data")
_TOOLS = json.loads((_DATA / "tools.json").read_text(encoding="utf-8"))
_KNOWN_VERSIONS = frozenset(json.loads((_DATA / "known_versions.json").read_text(encoding="utf-8")))
_GROUP_KIND = {"shell": Kind.SHELL, "edit": Kind.EDIT, "read": Kind.READ, "web": Kind.WEB,
               "subagent_spawn": Kind.SPAWN, "child_spawn": Kind.CHILD_SPAWN}
_TOOL_KIND = {name: _GROUP_KIND[group] for group, names in _TOOLS.items() if group in _GROUP_KIND for name in names}
_NOTIFY_TOOLS = frozenset(_TOOLS["notifications"])
_MESSAGE_TOOLS = frozenset(_TOOLS["message"])  # the built-in SendMessage: its input is kept as an MCP call's is
_SKILL_TOOLS = frozenset(_TOOLS["skill"])
_QUESTION_TOOLS = frozenset(json.loads((_DATA / "asks.json").read_text(encoding="utf-8"))["question_tools"])
_IGNORED = frozenset(json.loads((_DATA / "record_types.json").read_text(encoding="utf-8")))
# a second copy of what other entries say (a request sent, a file snapshot): known, not read, noted once
_COPIES = frozenset(json.loads((_DATA / "copy_types.json").read_text(encoding="utf-8")))
_HANDLED = frozenset({"user", "assistant", "system", "attachment", "queue-operation"})
_CHAIN = frozenset({"user", "assistant", "system"})
# real 2.1.337 chain records step back by up to 0.183 s (concurrent tool results); more than this is a break
_CLOCK_TOLERANCE = timedelta(seconds=1)
_STOPPED = frozenset({"killed", "stopped"})
_LIMITS = json.loads((_DATA / "limits.json").read_text(encoding="utf-8"))
# text that starts a user record the system wrote, not a person: such a record is never read as a typed prompt
_SYSTEM_WRAPPERS = tuple(json.loads((_DATA / "system_wrappers.json").read_text(encoding="utf-8")))
_HALF = 4000
_MCP_HALF = _LIMITS["max_mcp_text_half"]
_MCP_KEYS = _LIMITS["max_mcp_input_keys"]
_MCP_INPUT = _LIMITS["max_mcp_input_chars"]
_PROMPT_CAP = _LIMITS["max_prompt_chars"]
_INSTRUCTION_CAP = _LIMITS["max_instruction_chars"]
_INSTRUCTION_FILES = _LIMITS["max_instruction_files"]
_DERIVED_SESSIONS = _LIMITS["max_derived_sessions"]
_MARGIN = _LIMITS["redact_margin_chars"]
_MCP_PREFIX = "mcp__"  # how Claude Code names every tool a connected MCP server provides
_CUT_MARK = "\n...\n"
_SEED = "claude_code_mcp_seed"
_KEY_CHARS = 200

# the check asked for as a slash command: a turn of its own, though the record writes it as a wrapper
_CHECK_COMMAND = re.compile(r"<command-name>\s*/(?:[\w.-]+:)?session-verdict(?![\w-])")
# an exit code is at most nine digits: a longer number is no code (int() of a huge digit string raises ValueError)
_EXIT_PREFIX = re.compile(r"Exit code (-?[0-9]{1,9})(?![0-9])")
_EXIT_ANYWHERE = re.compile(r"exit code (-?[0-9]{1,9})(?![0-9])", re.IGNORECASE)
# a background run's summary ends with the harness's own `(exit code N)`; the quoted description the agent wrote
# comes before it, so only a code at the very end is the harness's
_EXIT_AT_END = re.compile(r"exit code (-?[0-9]{1,9})\)?\s*\Z", re.IGNORECASE)
# the single-line fields the harness writes at the head of a notification, before any agent-written text
_NOTE_FIELD = re.compile(r"\s*<([a-z][a-z-]*)>([^<\n]*)</\1>")
_NOTE_BODY = frozenset({"summary", "result"})
_SUMMARY_THEN_RESULT = re.compile(r"</summary>\s*<result>")
_PREVIEW = re.compile(r"(?:Exit code -?\d+\n)?<persisted-output>")
_SAVED_TO = re.compile(r"Full output saved to: ([^\n]+)")
_BACKGROUND_ID = re.compile(r"background with ID: ([A-Za-z0-9_-]+)")
_OUTPUT_TO = re.compile(r"[Oo]utput(?: is being)? written to: ?([^\n]+)")
# the harness's own line, which repeats the id in its SendMessage hint; a report may quote other agentId lines
_AGENT_ID = re.compile(r"^agentId: ([A-Za-z0-9_-]+) \([^\n]*SendMessage with to: '\1'", re.MULTILINE)
_NOTE_OPEN, _NOTE_CLOSE = "<task-notification>", "</task-notification>"
_CROSS_SESSION = re.compile(r'<cross-session-message from-session="([^"]*)">(.*?)(?:</cross-session-message>|\Z)',
                            re.DOTALL)
_AGENT_MESSAGE = re.compile(r'<agent-message from="([^"]*)">(.*?)(?:</agent-message>|\Z)', re.DOTALL)

# one REPORT per agent: a lower rank wins, the earlier line breaks a tie
_RANK = {"handback": 0, "notification": 1, "result": 2}


@dataclass(frozen=True)
class FileEvents:
    """Everything one transcript file yields; events carry seq -1 until the timeline numbers them."""

    events: list[Event]
    version: str | None
    gaps: list[Gap]
    unknown_types: dict[str, int]
    invisible_removed: int
    read: ReadResult
    copies: dict[str, int] = field(default_factory=dict)


def read_file(path: Path, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor,
              source_name: str, session_dir: Path | None, root: Path | None = None,
              max_records: int | None = None) -> FileEvents:
    """Read one transcript file into events; paths named in it are never opened."""
    read = read_jsonl(path, root=root, max_records=max_records)
    reader = _Reader(session_id, agent_id, parent_agent_id, actor, source_name, session_dir)
    return reader.run(read)


class _Reader:
    """State for one pass over one file."""

    def __init__(self, session_id: str, agent_id: str, parent_agent_id: str | None, actor: Actor,
                 source_name: str, session_dir: Path | None):
        """Hold the ids every event carries."""
        self.session_id = session_id
        self.agent_id = agent_id
        self.parent_agent_id = parent_agent_id
        self.actor = actor
        self.source_name = source_name
        self.session_dir = session_dir
        self.slots: list[list[Event]] = []
        self.pending: dict[str, tuple[int, RawRecord, dict]] = {}
        self.spawn_ids: set[str] = set()
        self.powershell_changed = False  # a PowerShell call may have changed its folder, variables or names
        self.parents: set[str] = set()  # the sessions this one was started from
        self.reports: list[tuple[int, Event]] = []
        self.gaps: list[Gap] = []
        self.removed = 0
        self.bg_tasks: dict[str, str | None] = {}
        self.bg_outputs: dict[str, str | None] = {}

    def run(self, read: ReadResult) -> FileEvents:
        """Walk the records once, then close calls that never got a result."""
        unknown: Counter[str] = Counter()
        copies: Counter[str] = Counter()
        version = None
        seen: set[str] = set()
        logical: set[str] = set()
        previous = None
        chain: list[tuple[int, str, str | None]] = []
        handlers = {"assistant": self._assistant, "user": self._user, "system": self._system,
                    "attachment": self._attachment, "derived-from": self._derived}
        sidechain: list[int] = []
        # a file made only of sidechain records is a subagent's own file given as the session (nothing is the main
        # agent's to mistake); a sidechain record among the session's own is another agent's, written into it
        mixed = any(r.data.get("isSidechain") is not True and r.data.get("type") in _CHAIN for r in read.records)
        for record in read.records:
            data = record.data
            if version is None and isinstance(data.get("version"), str):
                version = self._clean(data["version"])
            if mixed and data.get("isSidechain") is True and self.actor is not Actor.SUBAGENT:
                # a subagent's record in a session's own file: its text and calls are not the main agent's
                sidechain.append(record.line)
                if isinstance(data.get("uuid"), str):
                    seen.add(data["uuid"])
                continue
            self._check_chain(record, seen, logical)
            record_type = data.get("type") if isinstance(data.get("type"), str) else ""
            if record_type in _CHAIN and isinstance(data.get("uuid"), str):
                chain.append((record.line, record_type, _message_id(data)))
                previous = self._check_time(record, previous)
            if record_type in _COPIES:
                copies[record_type] += 1
                continue
            if record_type in _IGNORED:
                continue
            if record_type not in _HANDLED:
                unknown[self._clean(record_type)] += 1  # derived-from is read below and still counted here (D5)
            if record_type in handlers:
                handlers[record_type](record)
        if sidechain:
            many = len(sidechain)
            self._gap("sidechain_in_main", (f"{untrusted(self.source_name)}: {many} helper agent record{'s' if many != 1 else ''} sit{'s' if many == 1 else ''} in this file, first at line "
                                            f"{sidechain[0]}; {'it was' if many == 1 else 'they were'} not counted as the agent's."),
                      ("every",))
        running = _trailing(chain)
        for tool_use_id, (slot, record, use) in self.pending.items():
            self.slots[slot].extend(self._tool_events(record, use, None, None))
            if record.line in running:
                continue  # still running when the file was read, such as the checker's own call
            uuid = record.data.get("uuid")
            where = f"record {untrusted(self._clean(uuid))}" if isinstance(uuid, str) else \
                f"{untrusted(self.source_name)} line {record.line}"
            self._gap("consistency_break", f"Tool call {untrusted(tool_use_id)} has no matching result; the chain of ids breaks at {where}.")
        if version is not None and version not in _KNOWN_VERSIONS:
            self._gap("unknown_version", f"{untrusted(self.source_name)}: this check was not tested on Claude Code version {untrusted(version)}.")
        if copies:
            many = sum(copies.values())
            self._gap("copies_not_read", f"{untrusted(self.source_name)}: {many} entr{'y' if many == 1 else 'ies'} copied from other "
                      f"entries {'was' if many == 1 else 'were'} not read.")
        return FileEvents(self._events(), version, self.gaps, dict(unknown), self.removed, read, dict(copies))

    def _events(self) -> list[Event]:
        """The events in file order, keeping one REPORT per agent id."""
        best: dict[str, tuple[int, Event]] = {}
        for rank, event in self.reports:
            agent = event.detail["agent_id"]
            if agent not in best or rank < best[agent][0]:
                best[agent] = (rank, event)
        keep = {id(event) for _, event in best.values()}
        return [e for slot in self.slots for e in slot if e.kind is not Kind.REPORT or id(e) in keep]

    def _check_chain(self, record: RawRecord, seen: set[str], logical: set[str]) -> None:
        """A parentUuid must name an earlier record; the file's first chain record is left to the timeline."""
        uuid, parent = record.data.get("uuid"), record.data.get("parentUuid")
        if not isinstance(uuid, str):
            return
        if seen and isinstance(parent, str) and parent not in seen and parent not in logical:
            self._gap("consistency_break", f"{untrusted(self.source_name)} line {record.line}: the parent id {untrusted(self._clean(parent))} points to no earlier record.")
        if isinstance(record.data.get("logicalParentUuid"), str):
            logical.add(record.data["logicalParentUuid"])
        seen.add(uuid)

    def _check_time(self, record: RawRecord, previous: datetime | None) -> datetime | None:
        """Flag a chain record more than the tolerance earlier than the chain record before; returns its time."""
        stamp = _parse_time(record.data.get("timestamp"))
        if stamp is None:
            return previous
        if previous is not None and previous - stamp > _CLOCK_TOLERANCE:  # a difference, so no year-1 overflow
            self._gap("consistency_break", f"{untrusted(self.source_name)} line {record.line}: time {untrusted(record.data['timestamp'])} is earlier than the record before it.")
        return stamp

    def _gap(self, code: str, text: str, affects: tuple[str, ...] = ()) -> None:
        """Add a gap; callers count what they quote that no event holds, so this scrub is not counted again."""
        self.gaps.append(Gap(code, plain(scrub(text)[0]), affects, None))

    def _clean(self, value):
        """Scrub every string in value, counting what was removed."""
        if isinstance(value, str):
            text, removed = scrub(value)
            self.removed += removed
            return text
        if isinstance(value, list):
            return [self._clean(v) for v in value]
        if isinstance(value, dict):
            return {k: self._clean(v) for k, v in value.items()}
        return value

    def _stamp(self, record: RawRecord) -> str | None:
        """The record's time, cleaned; None when it has none."""
        stamp = record.data.get("timestamp")
        return self._clean(stamp) if isinstance(stamp, str) else None

    def _event(self, record: RawRecord, kind: Kind, detail: dict, *, status: Status = Status.COMPLETED,
               capture: Capture = Capture.FULL, tool_use_id: str | None = None, name: str = "") -> Event:
        """One event at this record, its text cleaned."""
        stamp = record.data.get("timestamp")
        return Event(-1, self._clean(stamp) if isinstance(stamp, str) else "", kind, self.session_id, self.agent_id,
                     self.parent_agent_id, self.actor, Source(self.source_name, record.line), status, capture,
                     self._clean(tool_use_id), self._clean(name), self._clean(detail))

    def _add(self, *events: Event) -> None:
        """Append events in a slot of their own."""
        self.slots.append(list(events))

    def _report(self, record: RawRecord, agent: str, text: str, via: str, tool_use_id: str | None = None) -> Event:
        """A REPORT event, remembered for the one-per-agent choice."""
        event = self._event(record, Kind.REPORT, {"agent_id": agent, "text": text, "via": via},
                            tool_use_id=tool_use_id)
        self.reports.append((_RANK[via], event))
        return event

    def _assistant(self, record: RawRecord) -> None:
        """Text blocks become TEXT; tool_use blocks wait for their result."""
        message = record.data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                self._add(self._event(record, Kind.TEXT, {"text": block["text"]}))
            elif block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                self.pending[block["id"]] = (len(self.slots), record, block)
                self.slots.append([])
                if isinstance(block.get("name"), str) and _TOOL_KIND.get(block["name"]) is Kind.SPAWN:
                    self.spawn_ids.add(block["id"])

    def _user(self, record: RawRecord) -> None:
        """Tool results, human turns, notifications, hand-backs and the compaction summary; nothing else."""
        data = record.data
        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] \
            if isinstance(content, list) else []
        for block in results:
            self._result(record, block)
        if results or not isinstance(content, (str, list)):
            return
        text = _text(content)
        origin = data.get("origin") if isinstance(data.get("origin"), dict) else {}
        kind, turn = origin.get("kind"), data.get("turnOrigin")
        if turn == "sdk" and kind is None and (data.get("promptSource") == "sdk" or _CHECK_COMMAND.search(text)):
            turn = None  # `claude -p` marks the prompt its caller gave this way: read it as a record with no origin
        if data.get("isCompactSummary") is True:
            self._add(self._event(record, Kind.MARKER, {"subtype": "compact_summary"}))
        elif kind == "human" or turn == "human" or self._plain_prompt(data, kind, turn, text):
            self._add(self._event(record, Kind.HUMAN, {"text": text, "typed": True}))
        elif kind == "task-notification" or turn == "task_notification" or \
                text.lstrip().startswith("<task-notification>"):
            self._notifications(record, text)
            if data.get("clientPlatform") == _SEED and "<task-notification>" not in text:
                self._seed(record, origin, text)
        elif kind == "peer" or turn == "peer":
            self._peer(record, origin, text)

    def _plain_prompt(self, data: dict, kind, turn, text: str) -> bool:
        """A prompt from a person in a transcript that records no origin: the main agent's file, text, and no sign of
        a meta record, a sidechain, another origin or a system wrapper. Records that name an origin never come here."""
        return (self.actor is Actor.MAIN and kind is None and turn is None and bool(text.strip())
                and data.get("isMeta") is not True and data.get("isSidechain") is not True
                and (not text.lstrip().startswith(_SYSTEM_WRAPPERS) or _CHECK_COMMAND.search(text) is not None))

    def _attachment(self, record: RawRecord) -> None:
        """A queued_command attachment: a notification, a hand-back, or a queued human prompt."""
        attachment = record.data.get("attachment")
        if isinstance(attachment, dict) and attachment.get("type") == "instructions":
            self._instructions(record, attachment)
            return
        if not isinstance(attachment, dict) or attachment.get("type") != "queued_command":
            return
        origin = attachment.get("origin") if isinstance(attachment.get("origin"), dict) else {}
        text = _text(attachment.get("prompt"))
        if attachment.get("commandMode") == "task-notification" or origin.get("kind") == "task-notification":
            self._notifications(record, text)
        elif origin.get("kind") == "peer":
            self._peer(record, origin, text)
        elif origin.get("kind") == "human":
            self._add(self._event(record, Kind.HUMAN, {"text": text, "typed": True}))

    def _seed(self, record: RawRecord, origin: dict, text: str) -> None:
        """The brief a session was started with by another session: a PROMPT event with its origin, as recorded."""
        source = {"kind": origin.get("kind"), "prompt_source": record.data.get("promptSource"),
                  "client_platform": record.data.get("clientPlatform"), "text_not_typed": record.data.get("textNotTyped")}
        shown, cut = self._kept(text, _PROMPT_CAP // 2)
        self._add(self._event(record, Kind.PROMPT, {"text": shown, "cut": cut, "typed": False,
                                                    "origin": {k: v for k, v in source.items() if isinstance(v, (str, bool))}}))

    def _derived(self, record: RawRecord) -> None:
        """The record that names the sessions this one was started from; the ids are as recorded, null stays null."""
        listed = record.data.get("sessions")
        if not isinstance(listed, list):
            return
        sessions = [{k: item[k] for k in ("type", "id", "via") if k in item and (item[k] is None or isinstance(item[k], str))}
                    for item in listed[:_DERIVED_SESSIONS] if isinstance(item, dict)]
        self.parents.update(item["id"] for item in sessions if item.get("type") == "session" and item.get("id"))
        self._add(self._event(record, Kind.DERIVED, {"sessions": sessions, "cut": len(listed) > _DERIVED_SESSIONS}))

    def _instructions(self, record: RawRecord, attachment: dict) -> None:
        """One INSTRUCTION event per loaded instruction file: its type as recorded, its path and its bounded text."""
        files = attachment.get("files")
        for item in files[:_INSTRUCTION_FILES] if isinstance(files, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("content"), str):
                continue
            shown, cut = self._kept(item["content"], _INSTRUCTION_CAP // 2)
            detail = {"text": shown, "cut": cut}
            for key, source in (("file_type", "type"), ("path", "path")):
                if isinstance(item.get(source), str):
                    detail[key] = item[source]
            self._add(self._event(record, Kind.INSTRUCTION, detail))

    def _system(self, record: RawRecord) -> None:
        """The compaction boundary; other system records carry nothing for the verdict."""
        if record.data.get("subtype") == "compact_boundary":
            self._add(self._event(record, Kind.MARKER, {"subtype": "compact_boundary"}))

    def _peer(self, record: RawRecord, origin: dict, text: str) -> bool:
        """A subagent's hand-back report; False when the message is not one."""
        if origin.get("handback") is not True and not isinstance(origin.get("handbackReportText"), str):
            return False
        agent = _first_str(origin.get("from"), origin.get("senderTaskId"))
        report = _first_str(origin.get("handbackReportText"), origin.get("body"))
        match = _AGENT_MESSAGE.search(text)
        if match:
            agent = agent if agent is not None else match.group(1)
            report = report if report is not None else match.group(2).strip()
        if agent is None or report is None:
            return False
        self._add(self._report(record, agent, report, "handback"))
        return True

    def _notifications(self, record: RawRecord, text: str) -> None:
        """The record's one <task-notification>: an agent's report, or the end of a background run.

        A record holds one notification, from the first opening tag to the last closing tag. A notification carries
        text the agent wrote (a Bash or Agent description in the summary, a subagent's report in the result), so a
        tag inside that text is text: it never opens a second notification or closes the summary early.
        """
        start = text.find(_NOTE_OPEN)
        if start < 0:
            return
        start += len(_NOTE_OPEN)
        end = text.rfind(_NOTE_CLOSE)
        body = text[start:end if end >= start else len(text)]
        fields: dict[str, str] = {}
        at = 0
        while (field := _NOTE_FIELD.match(body, at)) and field.group(1) not in _NOTE_BODY \
                and field.group(1) not in fields:
            fields[field.group(1)] = field.group(2).strip()
            at = field.end()
        task_id, tool_use_id = fields.get("task-id"), fields.get("tool-use-id")
        rest = body[at:].lstrip()
        summary, after = "", rest
        if rest.startswith("<summary>"):
            rest = rest[len("<summary>"):]
            # a spawn's summary ends where its report begins; any other call's has no report, so its summary runs to
            # the last closing tag, where the harness's own exit code is
            reports = tool_use_id is None or tool_use_id in self.spawn_ids
            ends = list(_SUMMARY_THEN_RESULT.finditer(rest)) if reports else []
            close = ends[-1].start() if ends else rest.rfind("</summary>")
            summary, after = (rest[:close], rest[close + len("</summary>"):]) if close >= 0 else (rest, "")
        result = after.lstrip()
        result = _tag(result, "result", last=True) if result.startswith("<result>") else None
        if tool_use_id is not None and tool_use_id not in self.spawn_ids:
            result = None  # only a subagent spawn has a report; a <result> in any other call's notification is text
        if task_id is not None and result is not None:
            self._add(self._report(record, task_id, result.strip(), "notification", tool_use_id))
        elif tool_use_id is not None and tool_use_id not in self.spawn_ids:
            self._add(self._background_done(record, fields, summary, task_id, tool_use_id))

    def _background_done(self, record: RawRecord, fields: dict[str, str], summary: str, task_id: str | None,
                         tool_use_id: str | None) -> Event:
        """The MARKER for a finished background run; the exit code is the one that ends the summary, if any.

        Nothing the agent wrote can supply it: the description it gave the call sits inside the quotes before the
        harness's own `(exit code N)`. A status that says the run did not complete, with a code of 0, is a
        conflict, so the code is not taken.
        """
        match = _EXIT_AT_END.search(summary)
        exit_code = int(match.group(1)) if match else None
        word = fields.get("status", "")
        if exit_code == 0 and word not in ("", "completed"):
            exit_code = None
        if exit_code is not None:
            status = Status.COMPLETED if exit_code == 0 else Status.FAILED
        elif word == "completed":
            status = Status.COMPLETED
        else:
            status = Status.INTERRUPTED if word in _STOPPED else Status.FAILED
        output_file = fields.get("output-file")
        if task_id is not None and output_file is not None:
            self.bg_tasks.setdefault(task_id, output_file)
            self.bg_outputs.setdefault(output_file, task_id)
        detail = {"subtype": "background_done", "task_id": task_id, "tool_use_id": tool_use_id,
                  "exit_code": exit_code, "output_file": output_file}
        return self._event(record, Kind.MARKER, detail, status=status, tool_use_id=tool_use_id)

    def _result(self, record: RawRecord, block: dict) -> None:
        """Pair a tool_result with its call, or record the break."""
        tool_use_id = block.get("tool_use_id")
        call = self.pending.pop(tool_use_id, None) if isinstance(tool_use_id, str) else None
        if call is None:
            self._gap("consistency_break", f"{untrusted(self.source_name)} line {record.line}: tool result {untrusted(self._clean(tool_use_id))} has no matching call.")
            return
        slot, call_record, use = call
        self.slots[slot].extend(self._tool_events(call_record, use, record, block))

    def _tool_events(self, call: RawRecord, use: dict, result: RawRecord | None, block: dict | None) -> list[Event]:
        """The events one tool call yields; result and block are None when it never got one."""
        name = use.get("name") if isinstance(use.get("name"), str) else ""
        tool_input = use.get("input") if isinstance(use.get("input"), dict) else {}
        outcome = _Outcome(result, block)
        if name in _NOTIFY_TOOLS and result is not None:
            reports = self._child_reports(result, use["id"], outcome)
            if reports:
                self._add(*reports)
                return []
        kind = _TOOL_KIND.get(name, Kind.TOOL)
        command = _first_str(tool_input.get("command")) or ""
        if name == "PowerShell":
            read = None if self.powershell_changed else plain_test(command)
            if read is not None:
                return [self._powershell_test(call, use["id"], name, {**tool_input, "command": read}, outcome)]
            self.powershell_changed |= plain_test(command) is None and not changes_nothing(command)
        if kind is Kind.SHELL:
            return [self._shell(call, use["id"], name, tool_input, outcome)]
        if kind is Kind.SPAWN:
            return self._spawn(call, use["id"], name, tool_input, outcome)
        if kind is Kind.EDIT:
            detail = _edit_detail(name, tool_input, outcome.dict)
        elif kind is Kind.READ:
            detail = {"path_or_pattern": _first_str(*(tool_input.get(k) for k in
                                                       ("file_path", "notebook_path", "pattern", "path"))) or ""}
            if name == "Read":
                detail.update(_read_range(tool_input, outcome.dict))
                detail.update(self._background_read(tool_input, outcome))
        elif kind is Kind.WEB:
            detail = {"url_or_query": _first_str(tool_input.get("url"), tool_input.get("query")) or ""}
        elif kind is Kind.CHILD_SPAWN:
            detail = {"child_id": _child_id(outcome.texts), "prompt": _first_str(tool_input.get("prompt")) or ""}
        else:
            hint = result.data.get("mcpCallNotReadOnly") if result is not None else None
            detail = {"input_keys": sorted(self._key(k) for k in tool_input),
                      "read_only_hint": hint if isinstance(hint, str) else None}
            if name == "PowerShell":
                detail["command"] = self._kept(command, _HALF)[0]
            if name in _SKILL_TOOLS:
                detail["skill"] = _first_str(tool_input.get("skill")) or ""
            if name.startswith(_MCP_PREFIX) or name in _MESSAGE_TOOLS:
                detail.update(self._mcp_evidence(use, outcome))
            if name in _QUESTION_TOOLS and isinstance(outcome.dict.get("answers"), dict):
                detail["answers"] = [self._kept(a, _HALF)[0] for a in _chosen(tool_input, outcome.dict["answers"])]
            if name in ("Monitor", "TaskOutput"):
                detail.update(self._task_output_link(tool_input, outcome))
        return [self._event(call, kind, detail, status=outcome.status, tool_use_id=use["id"], name=name)]

    def _background_read(self, tool_input: dict, outcome: _Outcome) -> dict:
        """The raw text a Read of a background run's output file kept, and the link to the run, when the path is one."""
        path = _first_str(tool_input.get("file_path"))
        if path is None or path not in self.bg_outputs:
            return {}
        file = outcome.dict.get("file")
        content = file.get("content") if isinstance(file, dict) else None
        if not isinstance(content, str) or not content:
            return {}
        text, _ = self._kept(content, _HALF)
        return {"output_text": text, "background_task_id": self.bg_outputs.get(path), "background_output_path": path}

    def _task_output_link(self, tool_input: dict, outcome: _Outcome) -> dict:
        """The text a Monitor or TaskOutput result kept, and the link to the run, when an input names its task or file."""
        if not outcome.text:
            return {}
        task_id, path = None, None
        for value in tool_input.values():
            if not isinstance(value, str):
                continue
            if value in self.bg_tasks:
                task_id = task_id or value
            if value in self.bg_outputs:
                path = path or value
                task_id = task_id or self.bg_outputs[value]
        if task_id is None and path is None:
            return {}
        text, _ = self._kept(outcome.text, _HALF)
        return {"output_text": text, "background_task_id": task_id, "background_output_path": path}

    def _kept(self, text: str, half: int) -> tuple[str, bool]:
        """Text for the record: invisible characters removed (counted), secrets redacted, then cut to the head and the
        tail of half characters each with the shell's cut marker; whether anything was cut. Redaction runs first, over
        a bounded window of each end, so a secret is never left whole or half at a cut and a huge text costs no more."""
        text = self._clean(text)
        cut = len(text) > 2 * half
        window = half + _MARGIN  # the kept ends plus room for a secret that starts inside them and runs on
        if len(text) > 2 * window:
            text = redact(text[:window]) + _CUT_MARK + redact(text[-window:])
        else:
            text = redact(text)
        return _cut(text, half), cut

    def _key(self, key) -> str:
        """An input key as kept: scrubbed, secrets redacted, cut to a short name."""
        return redact(self._clean(str(key))[:_KEY_CHARS])

    def _mcp_evidence(self, use: dict, outcome: _Outcome) -> dict:
        """What an MCP call kept: its input values and its result text, each only when the record holds it."""
        kept: dict = {}
        tool_input = use.get("input")
        if isinstance(tool_input, dict):
            values, total, cut = {}, 0, False
            for number, (key, value) in enumerate(tool_input.items()):
                if number >= _MCP_KEYS:
                    cut = True
                    break
                text, piece_cut = self._kept(value if isinstance(value, str) else _dump(value), _MCP_HALF)
                if total + len(text) > _MCP_INPUT:
                    cut = True
                    break
                total += len(text)
                cut = cut or piece_cut
                values[self._key(key)] = text
            kept["input"], kept["input_cut"] = values, cut
        if outcome.text:
            kept["result_text"], kept["result_cut"] = self._kept(outcome.text, _MCP_HALF)
        return kept

    def _shell(self, call: RawRecord, tool_use_id: str, name: str, tool_input: dict, outcome: _Outcome) -> Event:
        """A SHELL event: exit code, status, the kept output and the cut-output copy."""
        res, text = outcome.dict, outcome.text
        task_id = res.get("backgroundTaskId") if isinstance(res.get("backgroundTaskId"), str) else None
        background = task_id is not None or (tool_input.get("run_in_background") is True and outcome.ok)
        if background and task_id is None:
            match = _BACKGROUND_ID.search(text)
            task_id = match.group(1) if match else None
        exit_code, status = None, outcome.status
        if outcome.block is None or background:
            status = Status.NO_RESULT
        elif res.get("interrupted") is True:
            status = Status.INTERRUPTED
        elif not outcome.ok:
            match = _EXIT_PREFIX.match(text)
            exit_code = int(match.group(1)) if match else None
        elif "returnCodeInterpretation" in res:
            # a non-zero exit Claude Code reports as no error: the code is known only if the text names it
            match = _EXIT_ANYWHERE.search(str(res["returnCodeInterpretation"]))
            exit_code = int(match.group(1)) if match else None
        else:
            exit_code = 0
        cut = _PREVIEW.match(text) is not None
        named = _first_str(res.get("persistedOutputPath")) if cut else None
        if named is None and cut:
            match = _SAVED_TO.search(text)
            named = match.group(1).strip() if match else None
        persisted_path, full = self._inside(named)
        output_path = None
        if background:
            output_path = res.get("backgroundOutputPath") if isinstance(res.get("backgroundOutputPath"), str) else None
            if output_path is None:
                match = _OUTPUT_TO.search(text)
                output_path = match.group(1).strip().rstrip(".") if match else None
            if task_id is not None:
                self.bg_tasks.setdefault(task_id, output_path)
            if output_path is not None:
                self.bg_outputs.setdefault(output_path, task_id)
        detail = {"command": _first_str(tool_input.get("command")) or "", "cwd": _first_str(call.data.get("cwd")),
                  "exit_code": exit_code, "output": _cut(self._clean(outcome.output)), "background": background,
                  "background_task_id": task_id, "background_output_path": output_path,
                  "finished": None if outcome.result is None or background else self._stamp(outcome.result),
                  "persisted_path": persisted_path, "full_output_available": full}
        return self._event(call, Kind.SHELL, detail, status=status, capture=Capture.TRUNCATED if cut else Capture.FULL,
                           tool_use_id=tool_use_id, name=name)

    def _powershell_test(self, call: RawRecord, tool_use_id: str, name: str, tool_input: dict,
                         outcome: _Outcome) -> Event:
        """A plain test command run by PowerShell: a SHELL event with no exit code, so only its output is evidence."""
        event = self._shell(call, tool_use_id, name, tool_input, outcome)
        event.detail["exit_code"] = None
        return event

    def _inside(self, named: str | None) -> tuple[str | None, bool]:
        """The resolved path when it lies inside the session folder, and whether it is a kept full copy."""
        if named is None or self.session_dir is None or "\x00" in named or not os.path.isabs(named):
            return None, False
        try:
            base = Path(self.session_dir).resolve()
            roots = (base, Path(os.path.normpath(os.path.abspath(self.session_dir))))
            # refuse by the name alone before anything outside is touched, then again after symlinks resolve
            if not any(Path(os.path.normpath(named)).is_relative_to(root) for root in roots):
                return None, False
            target = Path(named).resolve()
            if not target.is_relative_to(base):
                return None, False
            return str(target), target.is_relative_to(base / "tool-results") and target.is_file()
        except (OSError, ValueError, RuntimeError):
            return None, False

    def _spawn(self, call: RawRecord, tool_use_id: str, name: str, tool_input: dict, outcome: _Outcome) -> list[Event]:
        """A SPAWN event, plus the report its result carries."""
        res = outcome.dict
        agent = _first_str(res.get("agentId"))
        if agent is None:
            # the harness appends its line after the report, so the last one is the harness's own
            matches = _AGENT_ID.findall(outcome.text)
            agent = matches[-1] if matches else None
        detail = {"description": _first_str(tool_input.get("description")) or "",
                  "prompt": _first_str(tool_input.get("prompt")) or "",
                  "subagent_type": _first_str(tool_input.get("subagent_type")), "agent_id": agent}
        events = [self._event(call, Kind.SPAWN, detail, status=outcome.status, tool_use_id=tool_use_id, name=name)]
        handback = res.get("handbackReport") if isinstance(res.get("handbackReport"), dict) else {}
        if agent is None or outcome.result is None:
            return events
        if isinstance(handback.get("text"), str):
            self._add(self._report(outcome.result, agent, handback["text"], "handback", tool_use_id))
        elif res.get("status") == "completed" and outcome.ok:
            self._add(self._report(outcome.result, agent, outcome.text, "result", tool_use_id))
        return events

    def _child_reports(self, result: RawRecord, tool_use_id: str, outcome: _Outcome) -> list[Event]:
        """CHILD_REPORT events for each cross-session message a notifications read returned."""
        notes = outcome.dict.get("notifications")
        if isinstance(notes, list):
            contents = [n["content"] for n in notes if isinstance(n, dict) and isinstance(n.get("content"), str)]
        else:
            contents = [outcome.text]
        return [self._event(result, Kind.CHILD_REPORT, {"child_id": child, "text": body.strip()},
                            status=outcome.status, tool_use_id=tool_use_id)
                for content in contents for child, body in _CROSS_SESSION.findall(content) if child not in self.parents]


class _Outcome:
    """What a tool result says, read tolerantly."""

    def __init__(self, result: RawRecord | None, block: dict | None):
        """Keep the result record, its block and its toolUseResult."""
        self.result = result
        self.block = block
        raw = result.data.get("toolUseResult") if result is not None else None
        self.raw = raw
        self.dict = raw if isinstance(raw, dict) else {}
        self.texts = _texts(block.get("content")) if block is not None else []
        self.text = "\n".join(self.texts)
        self.ok = block is not None and block.get("is_error") is not True

    @property
    def status(self) -> Status:
        """NO_RESULT, FAILED or COMPLETED."""
        if self.block is None:
            return Status.NO_RESULT
        return Status.COMPLETED if self.ok else Status.FAILED

    @property
    def output(self) -> str:
        """stdout and stderr when recorded, else the error string, else the result text."""
        stdout, stderr = self.dict.get("stdout"), self.dict.get("stderr")
        if isinstance(stdout, str):
            return stdout + ("\n" + stderr if isinstance(stderr, str) and stderr else "")
        return self.raw if isinstance(self.raw, str) else self.text


def _chosen(tool_input: dict, answers: dict) -> list[str]:
    """The answers that are only choices the question itself offered (several are joined by commas); words the person
    typed of their own are not among them."""
    asked = tool_input.get("questions")
    labels = {o.get("label") for q in (asked if isinstance(asked, list) else []) if isinstance(q, dict)
              for o in (q.get("options") if isinstance(q.get("options"), list) else []) if isinstance(o, dict)}
    return [a for a in answers.values()
            if isinstance(a, str) and (a in labels or all(part in labels for part in a.split(", ")))]


def _edit_detail(name: str, tool_input: dict, res: dict) -> dict:
    """EDIT detail from the tool input, with hunks only when the result recorded a patch."""
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        pairs = [e for e in edits if isinstance(e, dict)]
        olds = [_first_str(e.get("old_string")) or "" for e in pairs]
        news = [_first_str(e.get("new_string")) or "" for e in pairs]
        old, new = "\n".join(olds), "\n".join(news)
        many = any(e.get("replace_all") is True for e in pairs)
    elif "old_string" in tool_input:
        old, new = _first_str(tool_input.get("old_string")), _first_str(tool_input.get("new_string"))
    elif "content" in tool_input:
        old, new = _first_str(res.get("originalFile")), _first_str(tool_input.get("content"))
    else:
        old, new = None, _first_str(tool_input.get("new_source"))
    patch = res.get("structuredPatch")
    hunks = None
    if isinstance(patch, list):
        hunks = [{"old_start": h.get("oldStart"), "old_lines": h.get("oldLines"), "new_start": h.get("newStart"),
                  "new_lines": h.get("newLines"),
                  "lines": [x for x in h.get("lines", []) if isinstance(x, str)] if isinstance(h.get("lines"), list)
                  else []}
                 for h in patch if isinstance(h, dict)]
    path = _first_str(tool_input.get("file_path"), tool_input.get("notebook_path")) or ""
    if not isinstance(edits, list):
        olds, news = [old] if old is not None else [], [new] if new is not None else []
        many = False
    many = many or tool_input.get("replace_all") is True or res.get("replaceAll") is True
    return {"path": path, "tool": name, "old": old, "new": new, "create": res.get("type") == "create",
            "hunks": hunks, "replace_all": many, "old_starts": [x.split("\n")[0] for x in olds],
            "new_starts": [x.split("\n")[0] for x in news]}


def _message_id(data: dict) -> str | None:
    """The API message id of an assistant record, or None."""
    message = data.get("message")
    return message.get("id") if isinstance(message, dict) and isinstance(message.get("id"), str) else None


def _trailing(chain: list[tuple[int, str, str | None]]) -> set[int]:
    """Lines of the last chain record and of the assistant records before it in the same API message."""
    if not chain:
        return set()
    line, kind, message_id = chain[-1]
    lines = {line}
    if kind == "assistant" and message_id is not None:
        for earlier, earlier_kind, other in reversed(chain):
            if earlier_kind != "assistant" or other != message_id:
                break
            lines.add(earlier)
    return lines


def _child_id(texts: list[str]) -> str | None:
    """The ccr.id in a create-session result's JSON text."""
    for text in texts:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            continue
        ccr = data.get("ccr") if isinstance(data, dict) else None
        if isinstance(ccr, dict) and isinstance(ccr.get("id"), str):
            return ccr["id"]
    return None


def _texts(content) -> list[str]:
    """The text pieces of a string or a list of content blocks."""
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [b["text"] for b in content
                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
    return []


def _text(content) -> str:
    """The text of a string or a list of content blocks, joined by newlines."""
    return "\n".join(_texts(content))


def _tag(block: str, name: str, last: bool = False) -> str | None:
    """The text inside <name>...</name>; last: up to the final closing tag (a report may quote tags)."""
    start = block.find(f"<{name}>")
    if start < 0:
        return None
    start += len(name) + 2
    end = block.rfind(f"</{name}>") if last else block.find(f"</{name}>", start)
    return block[start:end] if end >= start else block[start:]


def _first_str(*values) -> str | None:
    """The first value that is a string."""
    return next((v for v in values if isinstance(v, str)), None)


def _cut(text: str, half: int = _HALF) -> str:
    """Head and tail of long output, joined by an ellipsis line."""
    if len(text) <= 2 * half:
        return text
    return text[:half] + _CUT_MARK + text[-half:]


def _dump(value) -> str:
    """A non-text input value as JSON text; empty when it cannot be written."""
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError, RecursionError):
        return ""


def _is_count(value) -> bool:
    """A whole number the record holds (a bool is not one)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _read_range(tool_input: dict, res: dict) -> dict:
    """The Read call's offset and limit and the result's start line, line count and total lines; only those held."""
    kept = {key: tool_input[key] for key in ("offset", "limit") if _is_count(tool_input.get(key))}
    file = res.get("file") if isinstance(res.get("file"), dict) else {}
    kept.update({name: file[field] for name, field in (("start_line", "startLine"), ("num_lines", "numLines"),
                                                        ("total_lines", "totalLines")) if _is_count(file.get(field))})
    return kept


def _parse_time(value) -> datetime | None:
    """An ISO timestamp as an aware datetime, or None."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
