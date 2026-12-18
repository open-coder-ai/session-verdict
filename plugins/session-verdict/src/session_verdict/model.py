"""Shared model: enums and records used by every stage."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Actor(str, Enum):
    """Who produced an event."""

    MAIN = "main"
    SUBAGENT = "subagent"
    CHILD = "child_session"


class Status(str, Enum):
    """How a tool call ended."""

    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    NO_RESULT = "no_result"


class Capture(str, Enum):
    """How much of an event's output was captured."""

    FULL = "full"
    TRUNCATED = "truncated"
    SUMMARY_ONLY = "summary_only"


class Kind(str, Enum):
    """The kind of an event."""

    SHELL = "shell"
    EDIT = "edit"
    READ = "read"
    TOOL = "tool"
    WEB = "web"
    SPAWN = "spawn"
    REPORT = "report"
    CHILD_SPAWN = "child_spawn"
    CHILD_REPORT = "child_report"
    HUMAN = "human"
    TEXT = "text"
    MARKER = "marker"
    PROMPT = "prompt"
    INSTRUCTION = "instruction"
    DERIVED = "derived"


# kept as evidence for later items; no stage reads them yet, so none may change a verdict, a gap or a printed line
RECORD_ONLY = frozenset({Kind.PROMPT, Kind.INSTRUCTION, Kind.DERIVED})


class Level(str, Enum):
    """Evidence level of a judged claim, in the report's own words."""

    CHECKED_NOW = "Checked now"
    IN_SESSION = "In session"
    STALE = "Stale"
    FAILED = "Failed"
    NOT_BACKED = "Not backed"
    CANT_TELL = "Can't tell"
    MISMATCH = "Mismatch"


class Verdict(str, Enum):
    """The overall verdict."""

    DONE = "Done"
    PARTLY = "Partly done"
    NOT_DONE = "Not done"
    CANT_TELL = "Can't tell"


@dataclass(frozen=True)
class Source:
    """Where an event came from: file is "<sid>.jsonl", "<sid>/subagents/agent-<id>.jsonl" or "child:<id>"."""

    file: str
    line: int


@dataclass(frozen=True)
class Event:
    """One normalised transcript event; detail keys depend on kind."""

    seq: int
    timestamp: str
    kind: Kind
    session_id: str
    agent_id: str
    parent_agent_id: str | None
    actor: Actor
    source: Source
    status: Status
    capture: Capture
    tool_use_id: str | None
    name: str
    detail: dict


@dataclass(frozen=True)
class Gap:
    """Something the checker could not see; affects is claim ids, ("every",) or (); subject links it as data."""

    code: str
    text: str
    affects: tuple[str, ...]
    next_step: str | None
    subject: str | None = None


@dataclass(frozen=True)
class Claim:
    """A completion claim; topic is test|lint|build|typecheck|all|ci|review, scope is all|subset."""

    id: str
    text: str
    topic: str
    scope: str
    count: int | None
    event_seq: int
    agent_id: str
    final: bool
    carried_from: str | None = None  # when the final report had no claim: the time of the earlier report this was taken from
    exact: bool = False  # the count is a sum the report spelled out, so a run that shows more or fewer contradicts it


@dataclass(frozen=True)
class Judgement:
    """A claim with its evidence level."""

    claim: Claim
    level: Level
    evidence: str
    said_by: str
    evidence_seq: int | None
    reason: str
    notes: tuple[str, ...]


@dataclass(frozen=True)
class Mismatch:
    """A subagent report that disagrees with that agent's own record."""

    agent_id: str
    report_text: str
    own_record: str
    line: int
    relayed: bool


@dataclass(frozen=True)
class RerunResult:
    """Result of one re-run; outcome is pass|failed|could_not_run."""

    name: str
    argv: tuple[str, ...]
    outcome: str
    reason: str
    exit_code: int | None
    signal: int | None
    passed: int | None
    failed: int | None
    code_checked: str
    skipped: int | None = None
    per_test: tuple[tuple[str, str], ...] = ()
    results_untrusted: bool = False
    fails_at_base: bool = False  # the same tests also fail when the command is run at the base commit
    environment: bool = False  # could not run because of the environment (a tool, a dependency, a file, a service, time)


@dataclass(frozen=True)
class AgentInfo:
    """One agent seen in the session."""

    agent_id: str
    parent_agent_id: str | None
    actor: Actor
    linked: bool
    finished: bool
    spawn_seq: int | None
    description: str
    file: str


@dataclass
class Timeline:
    """The whole session as events, agents and gaps."""

    session_id: str
    cwd: str | None
    version: str | None
    events: list[Event]
    agents: dict[str, AgentInfo]
    gaps: list[Gap]
    transcript_hashes: dict[str, str]
    first_timestamp: str | None
    invisible_removed: int
