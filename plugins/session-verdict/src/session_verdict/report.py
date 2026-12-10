"""Render the report in its fixed Markdown layout, from the decision and what was judged."""
from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .asks import Asks
from .model import Judgement, Level, Mismatch, RerunResult, Verdict
from .risk import ReadFirst, shown
from .text import inline, plain, redact, scrub, short_id, untrusted
from .verdict import Decision, claim_text

SCHEMA = 1
_NEXT = json.loads((Path(__file__).with_name("data") / "next.json").read_text(encoding="utf-8"))
_WIDTH = 118
# a word Markdown reads as the start of a block when it begins a line: an ordered-list marker or a fence
_MARKER = re.compile(r"\d{1,9}[.)]|``.*")
_PIPE = re.compile(r"(\\*)\|")


@dataclass(frozen=True)
class RunFacts:
    """The facts of the run the footer shows; mode is "independently" or "in-session"."""

    session_id: str
    branch: str | None
    head: str | None
    tree: str | None
    base_ref: str | None
    base_commit: str | None
    mode: str
    record_path_display: str
    base_chosen: str
    record_note: str = ""
    read_from: str | None = None


@dataclass(frozen=True)
class Outcome:
    """Everything the report shows; subagent_count counts subagents only, not child sessions."""

    decision: Decision
    judgements: tuple[Judgement, ...]
    reruns: tuple[RerunResult, ...]
    mismatches: tuple[Mismatch, ...]
    subagent_count: int
    earlier_claims: int
    facts: RunFacts
    read_first: ReadFirst | None = None
    asks: Asks | None = None


def render(outcome: Outcome) -> str:
    """The report: the same sections in the same order every time; raw values are redacted where they enter."""
    decision = outcome.decision
    sections = [f"# Session verdict: {decision.verdict.value}", f"**Why:** {decision.why}"]
    if decision.attention:
        sections.append(f"## Needs your attention\n\n{_items(decision.attention, numbered=True)}")
    if outcome.asks is not None and (outcome.asks.rows or outcome.asks.notes):
        sections.append(_asks(outcome.asks))
    if outcome.judgements:
        sections.append(f"## Final claims ({len(outcome.judgements)})\n\n{_claims(outcome.judgements)}")
    if outcome.read_first is not None and outcome.read_first.rows:
        sections.append(_read_first(outcome.read_first))
    if outcome.reruns:
        sections.append(f"## Re-runs\n\n{_reruns(outcome.reruns)}")
    if outcome.subagent_count or outcome.mismatches:
        sections.append(_subagents(outcome))
    note = next_note(outcome)
    if note is not None:
        sections.append(f"## Next\n\n{note}")
    seen = _items(decision.could_not_see, numbered=False) if decision.could_not_see else "Nothing."
    sections.append(f"## What I could not see\n\n{seen}")
    sections.append(f"---\n{_footer(outcome)}")
    return "\n\n".join(sections) + "\n"


def _numbers(ns: list[int]) -> str:
    """Row numbers in words: 1, or 1 and 2, or 1, 2 and 3."""
    return ", ".join(map(str, ns[:-1])) + (" and " if len(ns) > 1 else "") + str(ns[-1])


def _named(forms: list[str], ns: list[int]) -> str:
    """One kind of row named by its numbers, in the singular or plural wording."""
    return forms[len(ns) > 1].format(n=_numbers(ns))


def _quoted(forms: list[str], texts: list[str]) -> str:
    """Claim rows named by their own quoted text, since the table has no number column."""
    return forms[len(texts) > 1].format(n=_numbers_text(texts))


def _numbers_text(texts: list[str]) -> str:
    """Quoted texts in words: "a", or "a" and "b", or "a", "b" and "c" (each already quoted)."""
    return ", ".join(texts[:-1]) + (" and " if len(texts) > 1 else "") + texts[-1]


def next_note(outcome: Outcome) -> str | None:
    """The NEXT line: which rows a fix message or PR description is written from. No message is built here.

    The words themselves come from the skill, each line quoting a row; this only names the rows (an attention item by its number, a claim by its quoted text), so each
    row's text is printed once, where it already is. Can't tell has no NEXT; so has a verdict with no row to name.
    """
    verdict = outcome.decision.verdict
    judged = outcome.judgements
    if verdict in (Verdict.PARTLY, Verdict.NOT_DONE):
        kind, rows = "fix", []
        if outcome.decision.attention:
            rows.append(_named(_NEXT["attention"], list(range(1, len(outcome.decision.attention) + 1))))
        bad = [claim_text(j.claim.text) for j in judged
               if j.level in (Level.FAILED, Level.STALE, Level.NOT_BACKED)]
        if bad:
            rows.append(_quoted(_NEXT["claims_fix"], bad))
    elif verdict is Verdict.DONE:
        kind, rows = "pr", []
        good = [claim_text(j.claim.text) for j in judged if j.level in (Level.CHECKED_NOW, Level.IN_SESSION)]
        if good:
            rows.append(_quoted(_NEXT["claims_pr"], good))
        if outcome.reruns:
            rows.append(_NEXT["reruns"])
        if outcome.read_first is not None and outcome.read_first.rows:
            rows.append(_NEXT["read_first"])
    else:
        return None
    if not rows:
        return None
    return _NEXT[kind].format(rows=", ".join(rows[:-1]) + (" and " if len(rows) > 1 else "") + rows[-1])


def _breakable(before: str, word: str) -> bool:
    """Whether a wrapped line may end at before and the next start at word: never after a label, never at a block."""
    if not before or not word or before.endswith(":"):
        return False
    first = word[0]
    return (first.isalnum() or first in "\"'(`") and not _MARKER.fullmatch(word)


def _wrap(text: str, prefix: str) -> str:
    """Text after prefix, wrapped at the report's width with continuation lines indented under it."""
    words = text.split(" ")
    units = [words[0]]
    for before, word in itertools.pairwise(words):
        if _breakable(before, word):
            units.append(word)
        else:
            units[-1] += " " + word
    lines = [prefix + units[0]]
    for unit in units[1:]:
        if len(lines[-1]) + 1 + len(unit) <= _WIDTH:
            lines[-1] += " " + unit
        else:
            lines.append(" " * len(prefix) + unit)
    return "\n".join(lines)


def _items(lines: tuple[str, ...], *, numbered: bool) -> str:
    """A numbered or bulleted list; a line's block after a blank line is indented under its item."""
    out = []
    for n, line in enumerate(lines, 1):
        prefix = f"{n}. " if numbered else "- "
        head, gap, block = line.partition("\n\n")
        item = _wrap(head, prefix)
        if gap:
            indent = " " * len(prefix)
            item += "\n\n" + "\n".join(indent + b if b else "" for b in block.split("\n"))
            item += "\n" if n < len(lines) else ""
        out.append(item)
    return "\n".join(out)


def _cell(text: str) -> str:
    """Text for one table cell: a pipe after an even run of backslashes gets one more, so none can end the cell."""
    return _PIPE.sub(lambda m: m.group() if len(m.group(1)) % 2 else m.group(1) + "\\|", text)


def _table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    """A Markdown table."""
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _claims(judgements: tuple[Judgement, ...]) -> str:
    """One row per final claim: its level as a word, its quoted text, its evidence and who said it."""
    rows = [(j.level.value, claim_text(j.claim.text), j.evidence, j.said_by) for j in judgements]
    return _table(("Level", "Claim", "Evidence", "Said by"), rows)


_URL = re.compile(r"(?i)\b(https?|ftp)://|\bwww\.")
_EMPHASIS = re.compile(r"([_*~])")


def _ask_text(text: str) -> str:
    """An ask as Markdown text: a bare URL or www. address cannot link, and _ * ~ cannot emphasise."""
    text = _URL.sub(lambda m: m.group().replace(":", "\\:").replace("/", "\\/").replace(".", "\\."), plain(untrusted(text)))
    return _EMPHASIS.sub(r"\\\1", text)


def _asks(asks: Asks) -> str:
    """The section: one row per ask with its status, its text and the fact behind it; then any notes."""
    rows = [(a.status, _ask_text(a.ask), a.evidence) for a in asks.rows]
    body = [_table(("Status", "Ask", "Evidence"), rows)] if rows else []
    return "## What you asked\n\n" + "\n\n".join([*body, *asks.notes])


def read_first_parts(read_first: ReadFirst) -> tuple[list[tuple[str, str, str]], list[str]]:
    """The listed files as (level, path, reason) in report text, and the sentences after them; shared with report.html."""
    rows, more = shown(read_first)
    listed = [(r.level, "`" + inline(untrusted(r.path)) + "`", plain(untrusted(r.reason))) for r in rows]
    tail = [more] if more else []
    if read_first.note:
        note = plain(untrusted(read_first.note))
        tail.append(f"Note: {note}.")
    return listed, tail


def _read_first(read_first: ReadFirst) -> str:
    """The section: the changed files ranked HIGH first with one reason each, capped, then what is not shown."""
    listed, tail = read_first_parts(read_first)
    body = [_table(("Risk", "File", "Why"), listed)] if listed else []
    return "## Read before you commit\n\n" + "\n\n".join([*body, *tail])


def _result(r: RerunResult) -> str:
    """A re-run's Result cell."""
    if r.outcome == "could_not_run":
        return f"could not run: {plain(redact(r.reason))}"
    if r.signal is not None:
        return f"killed by signal {r.signal}"
    shown = f"exit {r.exit_code}" if r.exit_code is not None else "no exit code"
    counts = [f"{r.failed} failed"] if r.failed else []
    counts += [f"{r.passed} passed"] if r.passed is not None else []
    return ", ".join([shown, *counts])


def _reruns(reruns: tuple[RerunResult, ...]) -> str:
    """One row per configured command: its name, how it ended and what code it checked."""
    rows = [(plain(redact(r.name)), _result(r), plain(r.code_checked) or "no copy was made") for r in reruns]
    return _table(("Command", "Result", "Code checked"), rows)


def _who(agent: str) -> str:
    """A reporting agent's shortened id."""
    if agent.startswith("child:"):
        return f"child {plain(short_id('child', redact(agent.removeprefix('child:'))))}"
    return plain(short_id("agent", redact(agent)))


def _subagents(outcome: Outcome) -> str:
    """The section: one line when every report matches; else a row per mismatch and a line for the rest."""
    agents = {m.agent_id for m in outcome.mismatches}
    children = {a for a in agents if a.startswith("child:")}
    # the count covers every agent the section names: the subagents, and any child session shown in a row
    count = max(outcome.subagent_count, len(agents - children)) + len(children)
    head = f"## Subagents ({count})\n\n"
    if not outcome.mismatches:
        return head + "Every report matches its own record."
    rows = []
    for m in outcome.mismatches:
        own = f"no run of it; the report is at line {m.line}" if m.own_record == "never ran" else \
            f"{m.own_record}, line {m.line}"
        rows.append((_who(m.agent_id), claim_text(m.report_text), own, "Mismatch"))
    table = head + _table(("Subagent", "Report", "Own record", "Level"), rows)
    others = count - len(agents)
    if others == 1:
        return f"{table}\n\nThe other report matches its record."
    if others > 1:
        return f"{table}\n\nThe other {others} reports match their records."
    return table


def _footer(outcome: Outcome) -> str:
    """The earlier-claims count, the facts of the run, the schema and the record path."""
    f = outcome.facts
    n = outcome.earlier_claims
    earlier = f"Earlier claims: {n}, not judged (listed in the record)." if n else "Earlier claims: 0."
    branch = f"repo branch {_value(f.branch)}" if f.branch is not None else "repo no branch"
    head = f"head {plain(short_id('commit', redact(f.head)))}" if f.head is not None else "head none"
    tree = f"tree {plain(short_id('commit', redact(f.tree)))}" if f.tree is not None else "tree none"
    commit = plain(short_id("commit", redact(f.base_commit))) if f.base_commit is not None else "none"
    base = f"base {_value(f.base_ref)} @ {commit}" if f.base_ref is not None and f.base_commit is not None else \
        f"base {commit}"
    base += _chosen(f.base_chosen, f.base_commit is None and f.base_ref is not None, f.base_ref)
    facts = " | ".join((f"Session {plain(short_id('session', redact(f.session_id)))}", branch, head, tree, base,
                        f"run {_value(f.mode)}"))
    run = "\nThe re-run is not a sandbox, and cleanup of what it started is best effort." if outcome.reruns else ""
    source = f"\nTranscript read from the file {_value(f.read_from)}." if f.read_from is not None else ""
    return f"{earlier}{run}\n{facts}{source}\nReport schema {SCHEMA} | record: {_value(f.record_path_display)}{f.record_note}"


def _chosen(how: str, refused: bool = False, ref: str | None = None) -> str:
    """How the base was chosen, in the footer's two fixed wordings; a --base that gave no commit says so."""
    if how == "--base":
        return " (from `--base`, not used)" if refused else " (from `--base`)"
    if how == "--base-ref":
        return f" (from --base {_value(ref or '')}, a ref the agent could change, not independent)"
    if how == "origin/HEAD":
        return " (from origin/HEAD, not independent)"
    return f" (from {_value(how)})"


def _value(text: str) -> str:
    """One untrusted fact for the footer's prose: scrubbed, redacted, then made plain."""
    return plain(redact(scrub(text)[0]))
