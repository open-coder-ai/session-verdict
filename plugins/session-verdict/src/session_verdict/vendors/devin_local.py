"""Read one Devin Local session export into the events the Claude Code reader yields (SV-R1d).

Devin Desktop's local agent ("Devin Local", the same harness as the Devin CLI) keeps its sessions in a SQLite database.
The export is one session's rows as JSON, with the keys session, message_nodes, tool_call_state, subagent_heads and
session_window_tools. message_nodes form a tree (node_id, parent_node_id); the session names its main chain with
main_chain_id. This reader walks only that chain, from the named node up its parent links to the root, so a prompt
repeated on a branch is not read twice. Each tool call on the chain becomes one event.

Mapping (data/devin_tools.json): the ACP kind decides the event kind, and the tool name decides it when the kind is
absent. A failed update is a FAILED call. A command (kind execute, or a tool named exec) is a SHELL event whose exit
code is unknown ("none") unless its update content plainly states "Exit code N". No sample of this agent has run a
command, so that layout is UNCONFIRMED. Any other call is a TOOL event, kept and counted in unknown_types.

A missing node, a broken chain or an unreadable message is reported as a gap; nothing here raises on a bad row.
Nothing calls this reader yet.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import stat
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from ..model import Capture, Event, Gap, Kind, Source, Status
from ..readers import FileEvents
from ..records import ReadResult
from ..text import redact

_DATA = Path(__file__).resolve().parent.parent / "data"
_TOOLS = json.loads((_DATA / "devin_tools.json").read_text(encoding="utf-8"))
_BY_KIND = {name: Kind(value) for name, value in _TOOLS["by_kind"].items()}
_BY_TOOL = {name: Kind(value) for name, value in _TOOLS["by_tool"].items()}
_META_NAME = "cognition.ai/inferenceToolName"
_EXIT = re.compile(r"^Exit code (-?\d+)")
MAX_BYTES = 64 * 1024 * 1024

NOT_READ = "devin_export_not_read"
NO_MAIN = "devin_main_chain_missing"
BROKEN = "devin_parent_missing"
ORPHANS = "devin_orphan_nodes"
UNREADABLE = "devin_message_unreadable"
UNMATCHED = "devin_call_unmatched"
UNCONFIRMED_SHELL = "devin_command_unconfirmed"
EXPORT = "devin_export_read"
EXPORT_TEXT = "This session was read from a Devin Local export, not from the agent's own record of its shell."


class _Refused(Exception):
    """The export is not read; the message completes "The Devin export was not read: ..."."""


def read(source, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor, source_name: str,
         session_dir=None, root=None) -> FileEvents:
    """The events of one export file (plain JSON or gzipped JSON); session_dir and root are accepted and unused."""
    try:
        data = _bytes(os.fspath(source))
        if os.fspath(source).endswith(".gz"):
            data = _inflate(data)
        doc = json.loads(data.decode("utf-8"))
    except _Refused as exc:
        return _refused(str(exc))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _refused("it is not JSON")
    if not isinstance(doc, dict):
        return _refused("it is not a session export")
    digest = hashlib.sha256(data).hexdigest()
    return events_of(doc, session_id=session_id, agent_id=agent_id, parent_agent_id=parent_agent_id, actor=actor,
                     source_name=source_name, sha256=digest)


def events_of(doc: dict, *, session_id: str, agent_id: str, parent_agent_id: str | None, actor,
              source_name: str, sha256: str = "") -> FileEvents:
    """The events of an export already parsed: the main chain's tool calls, with the gaps the walk found."""
    chain, gaps = main_chain(doc)
    states = _states(doc)
    events: list[Event] = []
    unknown: Counter = Counter()
    unmatched = unreadable = commands = 0
    for node in chain:
        message = _message(node)
        if message is None:
            unreadable += 1
            continue
        if message.get("role") != "tool":
            continue
        call_id = message.get("tool_call_id")
        row = states.get(call_id) if isinstance(call_id, str) else None
        call = _json_field(row, "tool_call_json") if row is not None else None
        if call is None:
            unmatched += 1
            continue
        update = _json_field(row, "tool_call_update_json")
        name = _tool_name(call)
        kind = _kind(call, name)
        detail, status = _detail(kind, name, call, update)
        if kind is Kind.TOOL:
            unknown[name] += 1
        if kind is Kind.SHELL:
            commands += 1
        events.append(Event(-1, _iso(node.get("created_at")), kind, session_id, agent_id, parent_agent_id, actor,
                            Source(source_name, _line(node)), status, Capture.FULL, call_id, name, detail))
    if unreadable:
        gaps.append(Gap(UNREADABLE, f"{unreadable} message{'s' if unreadable != 1 else ''} on the main chain could not "
                                    "be read and were not used.", ("every",), None))
    if unmatched:
        gaps.append(Gap(UNMATCHED, f"{unmatched} tool result{'s' if unmatched != 1 else ''} on the main chain has no "
                                   "matching call record, so no event was made for it.", (), None))
    if commands:
        gaps.append(Gap(UNCONFIRMED_SHELL, "A command's exit status is unknown here unless its update states one: no "
                                           "sample of this agent has run a command, so this layout is unconfirmed.",
                        (), None))
    gaps.append(Gap(EXPORT, EXPORT_TEXT, ("every",), None))
    read_result = ReadResult(records=[], unreadable_lines=[], held_last_line=False, sha256=sha256)
    return FileEvents(events=events, version=None, gaps=gaps, unknown_types=dict(unknown), invisible_removed=0,
                      read=read_result)


def main_chain(doc: dict) -> tuple[list[dict], list[Gap]]:
    """The main chain's message nodes, root first, and the gaps the walk found; a missing parent ends the walk there."""
    nodes = {}
    for node in doc.get("message_nodes") or []:
        key = _int(node.get("node_id")) if isinstance(node, dict) else None
        if key is not None:
            nodes[key] = node
    gaps: list[Gap] = []
    orphans = sum(1 for node in nodes.values() if _parent(node) is not None and _parent(node) not in nodes)
    if orphans:
        many = orphans != 1
        gaps.append(Gap(ORPHANS, f"{orphans} node{'s' if many else ''} name{'' if many else 's'} a parent that is not "
                                 "in the export; a node off the main chain is not read either way.", (), None))
    session = _session(doc)
    main = _int(session.get("main_chain_id")) if session else None
    if main is None or main not in nodes:
        gaps.append(Gap(NO_MAIN, "The session's main chain node is not in the export, so no events were read.",
                        ("every",), None))
        return [], gaps
    chain, seen, cur = [], set(), main
    while cur is not None:
        if cur in seen:
            gaps.append(Gap(BROKEN, f"The main chain loops at node {cur}, so the walk stopped there.", ("every",),
                            None))
            break
        seen.add(cur)
        chain.append(nodes[cur])
        parent = _parent(nodes[cur])
        if parent is None:
            break
        if parent not in nodes:
            gaps.append(Gap(BROKEN, f"The main chain stops at node {cur}: its parent {parent} is not in the export, so "
                                    "the nodes above it were not read.", ("every",), None))
            break
        cur = parent
    chain.reverse()
    return chain, gaps


def _detail(kind: Kind, name: str, call: dict, update: dict | None) -> tuple[dict, Status]:
    """The detail and the status of one call, by kind."""
    status = _status(update)
    tool_input = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    path = _path(call)
    if kind is Kind.READ:
        detail = {"path_or_pattern": redact(path), "tool": name}
        for key in ("offset", "limit"):
            if isinstance(tool_input.get(key), int) and not isinstance(tool_input.get(key), bool):
                detail[key] = tool_input[key]
        return detail, status
    if kind is Kind.EDIT:
        return ({"path": redact(path), "tool": name, "old": None, "new": None, "create": False, "hunks": None,
                 "replace_all": False, "old_starts": [], "new_starts": []}, status)
    if kind is Kind.WEB:
        return {"url_or_query": redact(_text(tool_input.get("url") or tool_input.get("query")))}, status
    if kind is Kind.SHELL:
        # UNCONFIRMED: no sample has run a command; the exit code is taken only from an explicit "Exit code N" line
        code, evidence = _exit_code(update)
        command = _text(tool_input.get("command"))
        return ({"command": redact(command), "exit_code": code, "exit_evidence": evidence, "background": False,
                 "output": redact(_first_text(update))}, status)
    keys = sorted(str(key)[:200] for key in tool_input)
    return {"input_keys": keys, "read_only_hint": None}, status


def _exit_code(update: dict | None) -> tuple[int | None, str]:
    """(code, "numeric") when the update's first text plainly says "Exit code N"; otherwise (None, "none")."""
    match = _EXIT.match(_first_text(update))
    if match:
        return int(match.group(1)), "numeric"
    return None, "none"


def _kind(call: dict, name: str) -> Kind:
    """The kind of a call: the ACP kind when the table knows it, else the tool name, else an unknown tool."""
    kind = call.get("kind")
    if isinstance(kind, str) and kind in _BY_KIND:
        return _BY_KIND[kind]
    if name in _BY_TOOL:
        return _BY_TOOL[name]
    return Kind.TOOL


def _status(update: dict | None) -> Status:
    """COMPLETED or FAILED from the update's status; NO_RESULT when there is none or it is another word."""
    state = update.get("status") if isinstance(update, dict) else None
    if state == "completed":
        return Status.COMPLETED
    if state == "failed":
        return Status.FAILED
    return Status.NO_RESULT


def _tool_name(call: dict) -> str:
    """The tool's name as the agent's own inference names it, else its title, else empty."""
    meta = call.get("_meta") if isinstance(call.get("_meta"), dict) else {}
    name = meta.get(_META_NAME) or call.get("title")
    return name if isinstance(name, str) else ""


def _path(call: dict) -> str:
    """The first path a call names: its locations, then a diff's path in its content, then file_path in its input."""
    for loc in call.get("locations") or []:
        if isinstance(loc, dict) and isinstance(loc.get("path"), str):
            return loc["path"]
    for item in call.get("content") or []:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            return item["path"]
    tool_input = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    return _text(tool_input.get("file_path"))


def _first_text(update: dict | None) -> str:
    """The first text in an update's content, or empty."""
    for item in (update or {}).get("content") or []:
        if isinstance(item, dict) and isinstance(item.get("content"), dict):
            text = item["content"].get("text")
            if isinstance(text, str):
                return text
    return ""


def _states(doc: dict) -> dict:
    """tool_call_state rows keyed by tool_call_id."""
    rows = {}
    for row in doc.get("tool_call_state") or []:
        if isinstance(row, dict) and isinstance(row.get("tool_call_id"), str):
            rows[row["tool_call_id"]] = row
    return rows


def _session(doc: dict) -> dict | None:
    rows = doc.get("session")
    return rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None


def _parent(node: dict) -> int | None:
    return _int(node.get("parent_node_id"))


def _message(node: dict) -> dict | None:
    """The chat_message of a node as a dict, or None when it is not one."""
    raw = node.get("chat_message")
    value = _json_value(raw)
    return value if isinstance(value, dict) else None


def _json_field(row: dict, key: str) -> dict | None:
    value = _json_value(row.get(key))
    return value if isinstance(value, dict) else None


def _json_value(raw):
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            return None
    return raw


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _line(node: dict) -> int:
    row = _int(node.get("row_id"))
    return row if row is not None else _int(node.get("node_id")) or 0


def _iso(value) -> str:
    """A unix-seconds created_at as an ISO UTC time, or empty."""
    seconds = _int(value)
    if seconds is None:
        return ""
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _refused(reason: str) -> FileEvents:
    """No events, one gap that says why the export was not read."""
    gap = Gap(NOT_READ, f"The Devin export was not read: {reason}.", ("every",), None)
    return FileEvents(events=[], version=None, gaps=[gap], unknown_types={}, invisible_removed=0,
                      read=ReadResult(records=[], unreadable_lines=[], held_last_line=False, sha256="", refused=reason))


def _bytes(path: str) -> bytes:
    """The bytes of a regular file that is not a link and is no larger than MAX_BYTES; _Refused otherwise."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise _Refused(f"it could not be opened ({exc.strerror})") from exc
    if stat.S_ISLNK(info.st_mode):
        raise _Refused("it is a link")
    if not stat.S_ISREG(info.st_mode):
        raise _Refused("it is not a regular file")
    if info.st_size > MAX_BYTES:
        raise _Refused(f"it is larger than {MAX_BYTES} bytes")
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _Refused(f"it could not be opened ({exc.strerror})") from exc
    if len(data) > MAX_BYTES:
        raise _Refused(f"it is larger than {MAX_BYTES} bytes")
    return data


def _inflate(data: bytes) -> bytes:
    """The gunzipped bytes, capped at MAX_BYTES so a small archive cannot grow past the cap."""
    try:
        out = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_BYTES + 1)
    except (OSError, EOFError) as exc:
        raise _Refused("it is not a gzip file") from exc
    if len(out) > MAX_BYTES:
        raise _Refused(f"it is larger than {MAX_BYTES} bytes once unpacked")
    return out
