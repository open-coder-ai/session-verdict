"""Link subagent and child-session transcripts to the spawns that made them, and merge one numbered timeline."""
from __future__ import annotations

import dataclasses
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import records
from .actions import ChildRow, child_rows
from .locate import read_meta, subagent_files
from .model import RECORD_ONLY, Actor, AgentInfo, Event, Gap, Kind, Status, Timeline
from .readers import FileEvents, read_source
from .text import plain, quote, scrub, short_id, untrusted

_MAIN = "main"
_CHAIN = frozenset({"user", "assistant", "system"})
_COMPACTION = frozenset({"compact_boundary", "compact_summary"})
_EVERY = ("every",)
_FILE_ID = re.compile(r"[A-Za-z0-9_-]+")
_PREAMBLE = json.loads(Path(__file__).with_name("data").joinpath("cross_session.json").read_text(encoding="utf-8"))[
    "preamble"]


@dataclass
class _File:
    """One transcript read: whose it is, how it was linked, and its events."""

    agent_id: str
    parent: str | None
    actor: Actor
    source: str
    linked: bool
    finished: bool
    description: str
    spawn: Event | None
    read: FileEvents
    gaps: list[Gap]


def build_timeline(session_file: Path, children: dict[str, Path]) -> Timeline:
    """Read the main file, every subagent file and each passed-in child export into one timeline."""
    return _Builder(Path(session_file)).build(children)


class _Builder:
    """State for one timeline: the files read so far and the spawns they hold."""

    def __init__(self, session_file: Path):
        """Fix the session's id and folder."""
        self.session_file = session_file
        self.session_id = session_file.stem
        self.session_dir = session_file.with_suffix("")
        self.files: list[_File] = []
        self.spawns: dict[str, tuple[str, Event]] = {}
        self.removed = 0
        self.budget = records.MAX_RECORDS

    def build(self, children: dict[str, Path]) -> Timeline:
        """Read, link and merge; gaps come in file order, then the lineage gaps."""
        source = f"{self.session_id}.jsonl"
        main = self._read(self.session_file, _MAIN, None, Actor.MAIN, source, self.session_dir)
        self.files.append(_File(_MAIN, None, Actor.MAIN, source, True, True, "", None, main,
                                [*_file_gaps(main, source), *self._main_checks(main, source)]))
        self._index(_MAIN, main)
        self._subagents()
        missing = self._records_missing()
        self._children(children)
        events, seq_of = _merge(f.read.events for f in self.files)
        unreachable = self._unreachable(children, child_rows(events))
        agents = {f.agent_id: AgentInfo(f.agent_id, f.parent, f.actor, f.linked, f.finished,
                                        seq_of.get(id(f.spawn)) if f.spawn is not None else None, f.description,
                                        f.source)
                  for f in self.files}
        subagent_gaps = [g for f in self.files if f.actor is Actor.SUBAGENT for g in f.gaps]
        child_gaps = [g for f in self.files if f.actor is Actor.CHILD for g in f.gaps]
        gaps = _one_line_per_kind([*self.files[0].gaps, *subagent_gaps, *missing, *child_gaps, *unreachable],
                                  self.files)
        return Timeline(self.session_id, self._cwd(main), main.version, events, agents, gaps,
                        {f.source: f.read.read.sha256 for f in self.files},
                        next((e.timestamp for e in events if e.timestamp), None),
                        sum(f.read.invisible_removed for f in self.files) + self.removed)

    def _read(self, path: Path, agent_id: str, parent: str | None, actor: Actor, source: str,
              session_dir: Path | None, session_id: str | None = None) -> FileEvents:
        """Read one file with the ids its events carry; a child's events carry the child's id as session id."""
        # a transcript's links may not leave its own folder; a child export is a file the developer named
        root = None if actor is Actor.CHILD else self.session_file.parent if actor is Actor.MAIN else self.session_dir
        read = read_source(path, session_id=session_id or self.session_id, agent_id=agent_id, parent_agent_id=parent,
                           actor=actor, source_name=source, session_dir=session_dir, root=root,
                           max_records=self.budget)
        self.budget -= len(read.read.records)
        return read

    def _index(self, agent_id: str, read: FileEvents) -> None:
        """Remember a linked file's spawns; the first file to hold a tool_use id keeps it."""
        for event in read.events:
            if event.kind is Kind.SPAWN and event.tool_use_id is not None:
                self.spawns.setdefault(event.tool_use_id, (agent_id, event))

    def _subagents(self) -> None:
        """Link subagent files pass by pass until none links; the rest are read unlinked."""
        pending = []
        taken = {_MAIN}
        for path in subagent_files(self.session_file):
            source = path.relative_to(self.session_file.parent).as_posix()
            wanted = path.name[len("agent-"):-len(".jsonl")]
            # an id that is not a plain id, or is already in use, is replaced by the file's own name
            agent_id = wanted if _FILE_ID.fullmatch(wanted) and wanted not in taken else source
            taken.add(agent_id)
            pending.append((agent_id, path, source, read_meta(path, self.session_dir)))
        used: set[str] = set()
        linked = True
        while linked:
            linked = False
            for item in list(pending):
                agent_id, path, source, meta = item
                tool_use_id = meta.get("toolUseId") if meta is not None else None
                holder = self.spawns.get(tool_use_id) if isinstance(tool_use_id, str) else None
                # only a spawn in a file already linked counts, so a file never links through its own copy
                if holder is None or tool_use_id in used or holder[1].detail.get("agent_id") != agent_id:
                    continue
                used.add(tool_use_id)
                pending.remove(item)
                read = self._add_subagent(agent_id, path, source, meta, holder)
                self._index(agent_id, read)
                linked = True
        for agent_id, path, source, meta in pending:
            self._add_subagent(agent_id, path, source, meta, None)

    def _add_subagent(self, agent_id: str, path: Path, source: str, meta: dict | None,
                      holder: tuple[str, Event] | None) -> FileEvents:
        """Read one subagent file, linked to holder's spawn or unlinked, with its gaps."""
        parent, spawn = holder if holder is not None else (None, None)
        read = self._read(path, agent_id, parent, Actor.SUBAGENT, source, self.session_dir)
        finished = meta is not None and meta.get("finished") is True
        description = meta.get("description") if meta is not None else None
        if isinstance(description, str):
            description = self._clean(description)
        else:
            description = (spawn.detail.get("description") or "") if spawn is not None else ""
        gaps = _file_gaps(read, source)
        # a file that was not read says so once; nothing more is said of its link or whether it finished
        said = read.read.refused is None
        if holder is None and said:
            gaps.append(_gap("unlinked_subagent", f"{untrusted(source)}: subagent {untrusted(agent_id)} could not "
                                                  "be linked to a spawn call by its tool_use id and agent id.",
                             subject=f"agent:{agent_id}"))
        if not finished and said:
            gaps.append(_gap("unfinished_subagent", f"Subagent {untrusted(agent_id)} ({untrusted(description)}) had "
                                                    "not finished when its record was read."))
        self.files.append(_File(agent_id, parent, Actor.SUBAGENT, source, holder is not None, finished, description,
                                spawn, read, gaps))
        return read

    def _records_missing(self) -> list[Gap]:
        """One gap per agent id a spawn result names that has no transcript file."""
        have = {f.agent_id for f in self.files}
        gaps, seen = [], set()
        for event in _of_kind(self.files, Kind.SPAWN):
            agent = event.detail.get("agent_id")
            if agent is None or agent in have or agent in seen:
                continue
            seen.add(agent)
            described = untrusted(event.detail.get("description"))
            shown = short_id("agent", untrusted(agent))
            gaps.append(_gap("subagent_record_missing", f"Subagent {shown} ({described}): spawn call found, "
                                                        "transcript file not found.", subject=f"agent:{agent}"))
        return gaps

    def _children(self, children: dict[str, Path]) -> None:
        """Read each passed-in child export, linked to the CHILD_SPAWN in a linked file that names it."""
        spawns: dict[str, tuple[str, Event]] = {}
        for event in _of_kind([f for f in self.files if f.linked], Kind.CHILD_SPAWN):
            if event.detail.get("child_id") is not None:
                spawns.setdefault(event.detail["child_id"], (event.agent_id, event))
        for child_id in sorted(children):
            agent_id = f"child:{child_id}"
            parent, spawn = spawns.get(child_id, (None, None))
            # session_dir None: no path a child export names is ever resolved
            read = self._read(Path(children[child_id]), agent_id, parent, Actor.CHILD, agent_id, None, child_id)
            gaps = _file_gaps(read, agent_id)
            if spawn is None:
                gaps.append(_gap("unlinked_subagent", f"Child session export {untrusted(child_id)} was given but no "
                                                      "spawn in the record names it."))
            self.files.append(_File(agent_id, parent, Actor.CHILD, agent_id, spawn is not None, True, "", spawn,
                                    read, gaps))

    def _unreachable(self, children: dict[str, Path], rows: list[ChildRow]) -> list[Gap]:
        """One gap per child session started but not passed in, with what it was asked and reported, and the counts of
        the messages sent to it and the reports received from it (the fan-out ledger's rows)."""
        by_child = {row.child: row for row in rows}
        reports: dict[str, list[str]] = {}
        for event in _of_kind(self.files, Kind.CHILD_REPORT):
            texts = reports.setdefault(event.detail.get("child_id"), [])
            if event.detail.get("text") not in texts:
                texts.append(event.detail.get("text"))
        gaps, seen = [], set()
        for event in _of_kind(self.files, Kind.CHILD_SPAWN):
            child = event.detail.get("child_id")
            key = child if child is not None else event.tool_use_id
            if event.status is Status.FAILED or child in children or key in seen:
                continue
            seen.add(key)
            said = " ".join(_body(t) for t in reports.get(child, [])) if child is not None else ""
            row = by_child.get(child)
            sent, got = (row.messages, row.reports) if row is not None else (0, 0)
            shown = short_id("child", untrusted(child)) if child is not None else "(id unknown)"
            # the id comes from the record; only a plain id is put in a command for the developer to type
            copyable = child is not None and _FILE_ID.fullmatch(child) is not None and untrusted(child) == child
            step = f"export its transcript and pass `--child {child if copyable else '<id>'}=<file>`"
            gaps.append(_gap("child_unreachable", f"Child session {shown}: asked "
                                                  f"{quote(untrusted(event.detail.get('prompt') or ''))}, reported "
                                                  f"{quote(untrusted(said)) if said else 'nothing'}, "
                                                  f"{_counted(sent, 'message')} sent, "
                                                  f"{_counted(got, 'report')} received.", step,
                             f"child:{child}" if child is not None else None))
        return gaps

    def _main_checks(self, main: FileEvents, source: str) -> list[Gap]:
        """A first record chained to one outside the file; a first event that is not a human prompt."""
        gaps = []
        records = main.read.records
        uuids = {r.data["uuid"] for r in records if isinstance(r.data.get("uuid"), str)}
        first = next((r for r in records if r.data.get("type") in _CHAIN and isinstance(r.data.get("uuid"), str)),
                     None)
        parent = first.data.get("parentUuid") if first is not None else None
        if isinstance(parent, str) and parent not in uuids:
            gaps.append(_gap("possible_earlier_session", f"{untrusted(source)} line {first.line}: the first record's "
                                                         f"parentUuid {untrusted(self._clean(parent))} names no record "
                                                         "in this file, so an earlier session may not have been read."))
        compacted = any(e.kind is Kind.MARKER and e.detail.get("subtype") in _COMPACTION for e in main.events)
        opening = min((e for e in main.events if e.kind not in RECORD_ONLY), key=lambda e: e.source.line, default=None)
        if opening is not None and opening.kind is not Kind.HUMAN and not compacted:
            gaps.append(_gap("starts_mid_session", f"{untrusted(source)} line {opening.source.line}: the record "
                                                   f"starts with a {opening.kind.value} event, not a human prompt, "
                                                   "and has no compaction."))
        return gaps

    def _cwd(self, main: FileEvents) -> str | None:
        """The main file's first recorded cwd."""
        cwd = next((r.data["cwd"] for r in main.read.records if isinstance(r.data.get("cwd"), str)), None)
        return self._clean(cwd) if cwd is not None else None

    def _clean(self, text: str) -> str:
        """Scrub text no event holds, counting what was removed."""
        cleaned, removed = scrub(text)
        self.removed += removed
        return cleaned


def _file_gaps(read: FileEvents, source: str) -> list[Gap]:
    """The reader's gaps for one file, then its unknown record types, held last line and unreadable lines."""
    gaps = list(read.gaps)
    if read.read.refused is not None:
        gaps.append(_gap("file_refused", f"{untrusted(source)}: not read; {read.read.refused}.", affects=_EVERY))
    if read.read.oversize_lines:
        lines = read.read.oversize_lines
        what = f"{len(lines)} lines are longer than {records.MAX_LINE_BYTES} bytes and were" if len(lines) > 1 else \
            f"1 line is longer than {records.MAX_LINE_BYTES} bytes and was"
        gaps.append(_gap("oversize_lines", f"{untrusted(source)}: {what} not read (the first is line {lines[0]}).",
                         affects=_EVERY))
    if read.read.stopped_at is not None:
        gaps.append(_gap("record_cap", f"{untrusted(source)}: the cap of {records.MAX_RECORDS} records for one session "
                                       f"was reached at line {read.read.stopped_at}; the rest of the file was not "
                                       "read.", affects=_EVERY))
    if read.read.unreadable_stopped_at is not None:
        gaps.append(_gap("unreadable_cap", f"{untrusted(source)}: the cap of {records.MAX_UNREADABLE} lines that could "
                                           f"not be parsed was reached at line {read.read.unreadable_stopped_at}; the "
                                           "rest of the file was not read.", affects=_EVERY))
    if read.unknown_types:
        listed = ", ".join(f"{untrusted(name)} ({count})" for name, count in sorted(read.unknown_types.items()))
        gaps.append(_gap("unknown_record_types", f"{untrusted(source)}: record types this reader does not know: "
                                                 f"{listed}."))
    if read.read.held_last_line:
        gaps.append(_gap("held_last_line", f"{untrusted(source)}: the last line was half-written and was held back."))
    if read.read.unreadable_lines:
        gaps.append(_gap("unreadable_lines", f"{untrusted(source)}: {len(read.read.unreadable_lines)} lines could "
                                             "not be parsed."))
    return gaps


# gaps a reader raises once for each file it reads; a session says each kind once, with the count of files
_PER_FILE = ("unknown_version", "unknown_record_types")


def _one_line_per_kind(gaps: list[Gap], files: list[_File]) -> list[Gap]:
    """Each per-file kind as one gap for the whole session, put where its first file's gap was."""
    out: list[Gap] = []
    for gap in gaps:
        if gap.code not in _PER_FILE:
            out.append(gap)
        elif not any(g.code == gap.code for g in out):
            out.append(_summary(gap.code, files))
    return out


def _summary(code: str, files: list[_File]) -> Gap:
    """The one gap for a kind: the versions named, or the record types summed, and how many files hold each."""
    held = [f for f in files if any(g.code == code for g in f.gaps)]
    if code == "unknown_version":
        counts = Counter(untrusted(f.read.version) for f in held)
        if len(counts) == 1:
            version, n = next(iter(counts.items()))
            return _gap(code, f"Claude Code version {version} is not one this reader was tested on "
                              f"({_counted(n, 'file')}).")
        listed = ", ".join(f"{version} ({_counted(n, 'file')})" for version, n in sorted(counts.items()))
        return _gap(code, f"Claude Code versions {listed} are not ones this reader was tested on.")
    totals: Counter = Counter()
    for f in held:
        totals.update(f.read.unknown_types)
    listed = ", ".join(f"{untrusted(name)} ({count})" for name, count in sorted(totals.items()))
    # the subject holds the tools some readers only count (a Codex call with no event), so no one is blamed for a change
    tools = "\n".join(sorted(name.removeprefix("tool:") for name in totals if name.startswith("tool:")))
    return _gap(code, f"Record types this reader does not know ({_counted(len(held), 'file')}): {listed}.",
                subject=tools or None)


def _counted(n: int, noun: str) -> str:
    """`1 message` or `2 messages`."""
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _body(report) -> str:
    """A child's report with the platform's cross-session preamble cut off and its whitespace collapsed."""
    text = report.strip() if isinstance(report, str) else ""
    return " ".join(text.removeprefix(_PREAMBLE).split())


def _gap(code: str, text: str, next_step: str | None = None, subject: str | None = None,
         affects: tuple[str, ...] = ()) -> Gap:
    """A lineage gap, its untrusted text made one plain prose line; what it quotes was scrubbed or counted."""
    return Gap(code, plain(scrub(text)[0]), affects, scrub(next_step)[0] if next_step is not None else None, subject)


def _of_kind(files: list[_File], kind: Kind) -> list[Event]:
    """Every event of one kind, in file order."""
    return [e for f in files for e in f.read.events if e.kind is kind]


def _merge(groups) -> tuple[list[Event], dict[int, int]]:
    """Sort by (timestamp, file, line), number from 0, and map each original event's identity to its seq."""
    ordered = sorted((e for group in groups for e in group), key=lambda e: (e.timestamp, e.source.file, e.source.line))
    return [dataclasses.replace(e, seq=n) for n, e in enumerate(ordered)], {id(e): n for n, e in enumerate(ordered)}
