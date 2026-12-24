"""Render the report: one self-contained HTML page, with inline CSS, no network and no script.

A dark header holds the verdict and why. Below it a panel on the left lists the groups in reading order and the right
side shows one of them at a time, chosen with `:target`. Every id and style rule is made here from numbers, never from
the text of a record. A browser without `:has()`, and print, show every group in order.
"""
from __future__ import annotations

import dataclasses
import html
import re
import textwrap
from pathlib import Path

from .judge_text import _quoted_counts
from .model import Judgement, Level, Verdict
from .prohibitions import lowers_verdict
from .report import (
    Entry,
    Outcome,
    _footer,
    _result,
    _who,
    claim_entries,
    claims_cut_note,
    completed_parts,
    ledger_parts,
    listed_claims,
    next_note,
    prohibition_parts,
    read_first_parts,
    reports_failures,
    safety_parts,
    tasks_of,
    unseen_lines,
)
from .safety import DATA as SAFETY
from .text import controls, escape, plain, quote, redact, scrub, short_id, untrusted
from .verdict import (
    BAN_COMMIT_WHY,
    MISSING_COMMIT_WHY,
    NOT_COMMITTED_ASKED,
    RERUN_REASONS,
    SAID_COMMITTED_WHY,
    _cap,
    claim_text,
)

_DATA = Path(__file__).with_name("data")
_VERDICT_CLASS = {Verdict.DONE: "v-done", Verdict.PARTLY: "v-part", Verdict.NOT_DONE: "v-not",
                  Verdict.CANT_TELL: "v-unknown"}
# each verdict has its own mark beside its word and colour
_VERDICT_MARK = {Verdict.DONE: "\u2713", Verdict.PARTLY: "!", Verdict.NOT_DONE: "\u2715", Verdict.CANT_TELL: "?"}
_LEVEL_CLASS = {Level.CHECKED_NOW: "g-now", Level.IN_SESSION: "g-session", Level.STALE: "g-stale",
                Level.FAILED: "g-failed", Level.NOT_BACKED: "g-none", Level.CANT_TELL: "g-none",
                Level.MISMATCH: "g-failed"}
_LEVEL_MEANING = {
    Level.CHECKED_NOW: "The check ran this just now, on your current code.",
    Level.IN_SESSION: "The agent ran it on the current code. Only the agent's own record shows it.",
    Level.STALE: "The agent ran it, then changed the code.",
    Level.FAILED: "It ran and did not pass.",
    Level.NOT_BACKED: "Nothing ran it.",
    Level.CANT_TELL: "A record needed to judge it could not be read.",
    Level.MISMATCH: "A helper agent's report disagrees with its own record.",
}
# a backslash the shared cell texts (report.py) write before one of \ < [ ] * so a Markdown reader shows the character
_MARKDOWN_ESCAPE = re.compile(r"\\([\\<\[\]*])")
_GOLD_SHOWN = 3
_EDITS_SHOWN = 200
_SUMMARY_SHOWN = 5
_ASKS_NAMED = 2
_SENTENCE_WORDS = 20  # data/plain_limits.json: sentence_words
_FAILS_NOW = re.compile(r"\*\*`(.+?)` fails now\.\*\*")
# (words of an attention item, what to do about it)
_TASKS = (
    ("**The report says a test was added,", "Ask the agent to write the test, or to correct what it said."),
    ("**A file you named was not changed.**", "Ask the agent to make the change you asked for, or to say why not."),
    ("**Claimed a pass after a failed run.**", "Ask the agent to run the tests again and report the result."),
    ("**Claimed more tests than ran.**", "Ask the agent to report the real test counts."),
    ("**Test counts do not match the run.**", "Ask the agent to report the real test counts."),
    ("report does not match its record.**", "Ask the agent to check what the helper agent reported."),
    ("This session did not check the CI claim", "Check the CI result yourself."),
    ("**Files changed after the last check.**", "Ask the agent to run the tests again on the changed files."),
    ("The test copy lacks these git-ignored files", "Check the files the tests need that git does not track."),
)
_GAP_STEPS = {
    "no_setting": "Or save a settings file, so the check can run the tests itself.",
    "invalid_setting": "Fix the settings file on the starting branch.",
    "uncommitted_included": "Commit the uncommitted files, then check again.",
    "unattributed": "Look at the files changed outside the session, then check again.",
    "formatter_not_compared": "Look at the formatter's change, then check again.",
}
_SAFETY_TITLE = SAFETY["text"]["title"]
_OWN_VIEWS = 20  # claim entries with a view and a link of their own; the page does not grow a view for every claim
_GOOD = (Level.CHECKED_NOW, Level.IN_SESSION)


def _text(raw: str) -> str:
    """Untrusted text as HTML text: invisible characters dropped, secrets redacted, controls shown as \\xNN, escaped.

    A double underscore is written so that no value can spell a template placeholder.
    """
    clean = controls(escape(redact(scrub(str(raw))[0])))
    return html.escape(_MARKDOWN_ESCAPE.sub(r"\1", clean), quote=True).replace("__", "_&#95;")


def _inline(raw: str) -> str:
    """One line of the report's text as HTML: code spans become <code>, ** pairs become <strong>.

    Each piece is cleaned on its own (invisible characters, secrets, controls, escaping), so a secret-shaped word at
    the end of a code span cannot reach past its closing backtick and take the rest of the line with it.
    """
    tokens = re.split(r"(`[^`]*`|\*\*)", str(raw))
    marks = [i for i, t in enumerate(tokens) if t == "**"]
    # an unpaired ** stays as written
    paired = set(marks[: len(marks) - len(marks) % 2])
    out, opened = [], False
    for i, token in enumerate(tokens):
        if token == "**":
            if i in paired:
                opened = not opened
                out.append("<strong>" if opened else "</strong>")
            else:
                out.append("**")
        elif len(token) > 1 and token.startswith("`") and token.endswith("`"):
            out.append(f"<code>{_text(token[1:-1])}</code>")
        else:
            out.append(_text(token))
    return "".join(out)


def _section(title: str, body: str, kind: str = "") -> str:
    """One titled block of a view: the heading, then its body, on one line. kind styles it."""
    extra = f' data-kind="{kind}"' if kind else ""
    return f'<div class="tsec"{extra}><h2 class="th">{title}</h2>{body}</div>'


def _paragraphs(lines) -> str:
    return "".join(f"<p>{_inline(line)}</p>" for line in lines)


def _affects_a_claim(line: str) -> bool:
    """A gap that names a claim: its line says Affects, and not that it affects no final claim."""
    return "Affects: " in line and "Affects: no claim by the agent" not in line


def _list(tag: str, lines) -> str:
    """A numbered or bulleted list; a block after a blank line in an item is shown as preformatted text."""
    items = []
    for line in lines:
        head, gap, block = line.partition("\n\n")
        pre = f"<pre>{_text(textwrap.dedent(block).strip(chr(10)))}</pre>" if gap else ""
        items.append(f"<li>{_inline(head)}{pre}</li>")
    return f"<{tag}>" + "".join(items) + f"</{tag}>"


def _table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    """A table of plain cells."""
    head = "".join(f"<th>{_text(h)}</th>" for h in header)
    body = "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _row(kind: str, tag: str, what: str, evidence: str) -> str:
    """A tagged row; what and evidence are HTML already."""
    return (f'<div class="trow"><span class="tg {kind}">{_text(tag)}</span><span class="what">{what}</span>'
            f'<span class="ev">{evidence}</span></div>')


@dataclasses.dataclass(frozen=True)
class View:
    """What the right side shows at one time."""

    title: str  # the page's own words
    body: str
    count: int
    label: str = ""  # a claim's quoted text, as HTML, for the panel
    word: str = ""  # its evidence word, as HTML
    claim: int = 0  # the number of a claim view inside its group, from 1; 0 for a group


def _label(level: Level) -> str:
    """The evidence level as the page's chip says it."""
    return "Seen in the session" if level is Level.IN_SESSION else level.value


# the views of the groups


_ASK_CLASS = {"Met": "g-now", "Not met": "g-failed", "Not shown": "g-none", "Can't tell": "g-none"}
_RISK_CLASS = {"HIGH": "g-high", "MEDIUM": "g-med", "LOW": "g-low"}


def _request(outcome: Outcome) -> str:
    """The person's request, whole, its lines kept."""
    asks = outcome.asks
    text = asks.whole if asks.whole is not None else asks.request
    if text is None:
        return ""
    lines = "<br>".join(_text(line) for line in text.split("\n"))
    return f'<p>You asked: <span class="req">&quot;{lines}&quot;</span></p>'


def _asked(outcome: Outcome) -> list[View]:
    asks = outcome.asks
    if asks is None or not (asks.rows or asks.notes or asks.request is not None):
        return []
    rows = [_row(_ASK_CLASS[a.status], a.status, _text(a.ask), _inline(a.evidence)) for a in asks.rows]
    unnamed = asks.request is not None and not (rows and all(a.status == "Met" for a in asks.rows)) \
        and _why_unchecked(asks) == "no test names it"
    judge = ["No test names this, so whether the code is right is yours to judge."] if unnamed else []
    body = _section("What you asked", _request(outcome) + "".join(rows) + _paragraphs([*asks.notes, *judge]))
    return [View("What you asked", body, len(asks.rows) or int(asks.request is not None))]


def _speech(entry: Entry) -> tuple[list[str], list[str], bool]:
    """(the other wordings, the conflicts, whether the tool ran it again) of an entry."""
    first = entry.claims[0]
    words = " ".join(first.claim.text.split())
    others = list(dict.fromkeys(claim_text(j.claim.text) for j in entry.claims
                                if " ".join(j.claim.text.split()) != words))
    clashes = [f"Conflicts with claim {n}: the same run, other counts." for n in entry.conflicts]
    return others, clashes, first.level is Level.CHECKED_NOW or first.reason in RERUN_REASONS


def _evidence(entry: Entry) -> str:
    first = entry.claims[0]
    return f"{_inline(first.evidence)} · {_text(first.said_by)}"


def _claim_body(entry: Entry, number: int, total: int, cut: str) -> str:
    """One claim: what it said beside what the record shows, then the evidence, then its level."""
    first = entry.claims[0]
    others, clashes, fresh = _speech(entry)
    speakers = list(dict.fromkeys((j.evidence, j.said_by) for j in entry.claims))
    items = [f"<li>Said {len(entry.claims)} times.</li>"] if len(entry.claims) > 1 else []
    items += [f'<li>Also said as: <span class="req">{_text(o)}</span></li>' for o in others]
    items += [f"<li>{_inline(evidence)} · {_text(who)}</li>" for evidence, who in speakers[1:]]
    items += [f'<li class="clash">{_text(clash)}</li>' for clash in clashes]
    items.append("<li>A fresh check: the tool ran it again.</li>" if fresh else
                 "<li>From the record of the session. The tool did not run it again.</li>")
    level = _label(first.level)
    row = _row(_LEVEL_CLASS[first.level], level, _text(claim_text(first.claim.text)), _evidence(entry))
    meaning = f'<p class="lv">{_text(level)}: {_text(_LEVEL_MEANING[first.level])}</p>'
    body = row + f'<ul class="facts">{"".join(items)}</ul>' + meaning + cut
    return _section(f"What it said ({number} of {total})", body, "claim")


def _claim_rows(rest: list[tuple[int, Entry]], total: int) -> str:
    """The claims with no view of their own, one row each."""
    rows = []
    for number, entry in rest:
        others, clashes, fresh = _speech(entry)
        notes = [f"said {len(entry.claims)} times"] if len(entry.claims) > 1 else []
        notes += [f"also said as {_text(o)}" for o in others] + [_text(clash) for clash in clashes]
        notes += ["a fresh check"] if fresh else []
        lead = f"Claim {number}" + "".join(f" · {note}" for note in notes)
        rows.append(_row(_LEVEL_CLASS[entry.claims[0].level], _label(entry.claims[0].level),
                         _text(claim_text(entry.claims[0].claim.text)), f"{lead} · {_evidence(entry)}"))
    intro = "<p>From the record of the session, unless a row says a fresh check.</p>"
    return _section(f"What it said ({len(rest)} more of {total})", intro + "".join(rows), "claim-list")


def _claims(outcome: Outcome, entries: tuple[Entry, ...]) -> tuple[list[View], dict[int, int]]:
    """One view per claim entry, and for each entry's number the number of its view inside the group. Past
    `_OWN_VIEWS` entries, those that are least in need of a look share one last view."""
    total = len(entries)
    ranked = sorted(range(total), key=lambda i: (entries[i].claims[0].level in _GOOD and not entries[i].conflicts, i))
    own = sorted(ranked[:_OWN_VIEWS])
    cut = claims_cut_note(outcome)
    note = _paragraphs([cut] if cut else [])
    views, where = [], {}
    for at, index in enumerate(own, 1):
        entry, number = entries[index], index + 1
        first = entry.claims[0]
        words = [f"said {len(entry.claims)} times"] if len(entry.claims) > 1 else []
        words += ["two different counts"] if entry.conflicts else []
        word = f'<span class="nw {_LEVEL_CLASS[first.level]}">{_text(_label(first.level))}</span>'
        word += "".join(f'<span class="nm">{n}</span>' for n in words)
        views.append(View(f"Claim {number}", _claim_body(entry, number, total, note if at == 1 else ""), total,
                          _text(claim_text(first.claim.text)), word, at))
        where[number] = at
    rest = [(i + 1, entries[i]) for i in sorted(ranked[_OWN_VIEWS:])]
    if rest:
        views.append(View("The other claims", _claim_rows(rest, total), total, f"{len(rest)} more claims", "",
                          len(views) + 1))
        where.update({number: len(views) for number, _ in rest})
    return views, where


def _read_first(outcome: Outcome) -> tuple[str, int]:
    """One row per listed file: its risk as a tag, its path and its one reason; then what is not shown."""
    if outcome.read_first is None or not outcome.read_first.rows:
        return "", 0
    listed, tail = read_first_parts(outcome.read_first)
    rows = [_row(_RISK_CLASS[level], level, _inline(path), _inline(reason)) for level, path, reason in listed]
    return _section("Read before you commit", "".join(rows) + _paragraphs(tail), "files"), len(rows)


def _edited(outcome: Outcome) -> tuple[str, int]:
    """The agent's recorded edits, one line per file."""
    if not outcome.edits:
        return "", 0
    items = "".join(f'<li>{"Edited once" if n == 1 else f"Edited {n} times"}<span class="ccode">{_text(path)}</span></li>'
                    for path, n in outcome.edits[:_EDITS_SHOWN])
    more = len(outcome.edits) - _EDITS_SHOWN
    tail = f"<p>And {more} more files.</p>" if more > 0 else ""
    return _section("Files the agent edited", f"<ul>{items}</ul>{tail}"), len(outcome.edits)


def _actions(outcome: Outcome) -> tuple[str, int]:
    """One row per action the agent claims: its level as a tag, its sentence and the fact behind it; then the counts."""
    if outcome.ledger is None or not (outcome.ledger.rows or outcome.ledger.failed):
        return "", 0
    rows, tail = ledger_parts(outcome.ledger)
    body = "".join(_row(_LEVEL_CLASS[Level(level)], _label(Level(level)), _text(said), _inline(evidence))
                   for level, said, evidence in rows)
    return _section(f"Actions claimed ({len(rows)})", body + _paragraphs(tail)), len(rows)


def _rule_rows(rows) -> str:
    return "".join(_row("g-failed" if status == "Broken" else "g-none", status, _text(said), _inline(evidence))
                   for status, said, evidence in rows)


def _rules(outcome: Outcome) -> tuple[str, int]:
    """One row per prohibition the person set: its status as a tag, its sentence and what the record shows."""
    found = outcome.prohibitions
    if found is None or not (found.items or found.failed):
        return "", 0
    rows, tail = prohibition_parts(found)
    return _section(f"Your rules ({len(rows)})", _rule_rows(rows) + _paragraphs(tail)), len(rows)


def _safety(outcome: Outcome) -> list[View]:
    """What touched safety, one row each; with none, one sentence that says what was looked for."""
    if outcome.safety is None:
        return []
    rows, tail = safety_parts(outcome.safety)
    body = "".join(_row("g-stale" if tag != "mentioned" else "g-none", tag, _text(said), _inline(where))
                   for tag, said, where in rows)
    return [View(_SAFETY_TITLE, _section(_SAFETY_TITLE, body + _paragraphs(tail), "safety"), len(rows))]


def _reruns(outcome: Outcome, wanted: str) -> tuple[str, int]:
    """One row per configured command with this outcome."""
    rows = [(plain(redact(r.name)), _result(r), plain(r.code_checked) or "no copy was made")
            for r in outcome.reruns if r.outcome == wanted]
    if not rows:
        return "", 0
    return _section("Checks run again", _table(("Command", "Result", "Code checked"), rows)), len(rows)


def _subagents(outcome: Outcome) -> tuple[str, int]:
    """The helper agents: one line when every report matches, else a row per mismatch."""
    if not (outcome.subagent_count or outcome.mismatches):
        return "", 0
    agents = {m.agent_id for m in outcome.mismatches}
    children = {a for a in agents if a.startswith("child:")}
    count = max(outcome.subagent_count, len(agents - children)) + len(children)
    title = f"Helper agents ({count})"
    if not outcome.mismatches:
        return _section(title, "<p>Every report matches its own record.</p>"), count
    rows = []
    for m in outcome.mismatches:
        own = f"its record shows no run; the report is at line {m.line}" if m.own_record == "never ran" else \
            f"{m.own_record}, line {m.line}"
        rows.append((_who(m.agent_id), claim_text(m.report_text), own, "Mismatch"))
    body = _table(("Helper agent", "Report", "Own record", "Level"), rows)
    others = count - len(agents)
    if others == 1:
        body += "<p>The other report matches its record.</p>"
    elif others > 1:
        body += f"<p>The other {others} reports match their records.</p>"
    return _section(title, body), count


def _group(title: str, parts: list[tuple[str, int]]) -> list[View]:
    """One view of the parts that say something; no view when none does."""
    body = "\n".join(part for part, _ in parts if part)
    return [View(title, body, sum(count for part, count in parts if part))] if body else []


def _done(outcome: Outcome) -> list[View]:
    parts = [_edited(outcome), _read_first(outcome), _actions(outcome)]
    if outcome.prohibitions is None or not outcome.prohibitions.breaks:
        parts.append(_rules(outcome))
    if not outcome.mismatches:
        parts.append(_subagents(outcome))
    return _group("What was done", parts)


def _passed(outcome: Outcome, items: list[str]) -> list[View]:
    parts = [(_section("What passed", _list("ul", items)), len(items))] if items else []
    return _group("What passed", [*parts, _reruns(outcome, "pass")])


def _failed(outcome: Outcome, entries: tuple[Entry, ...], views_of: dict[int, int], items: list[str],
            tail: list[str]) -> list[View]:
    """Test reports with failures, claims that did not pass, re-runs that failed, broken rules and mismatches.
    views_of gives for each entry's number the number of the view that shows it."""
    lines = [_inline(item) for item in items]
    for number, entry in enumerate(entries, 1):
        first = entry.claims[0]
        if first.level in (Level.FAILED, Level.MISMATCH):
            how = "a test report with failures" if reports_failures(outcome, entry) else "did not pass"
            lines.append(f'{_text(claim_text(first.claim.text))}: {how}. <a href="#v{views_of[number]}">See the claim</a>')
    body = "<ul>" + "".join(f"<li>{line}</li>" for line in lines) + "</ul>" if lines else ""
    body += _paragraphs(tail)
    parts = [(_section("What failed", body), len(lines) + len(tail))] if body else []
    parts.append(_reruns(outcome, "failed"))
    if outcome.prohibitions is not None and outcome.prohibitions.breaks:
        parts.append(_rules(outcome))
    if outcome.mismatches:
        parts.append(_subagents(outcome))
    return _group("What failed", parts)


def _outside(outcome: Outcome) -> list[View]:
    lines = (*outcome.decision.outside, *outcome.decision.outside_lines)
    if not lines:
        return []
    title = "Files changed outside this session"
    return [View(title, _section(title, _list("ul", lines)), len(lines))]


def _unseen(outcome: Outcome) -> tuple[list[str], list[str], str]:
    """(every line, the lines that name a claim, the What I could not see block)."""
    unseen = [*outcome.decision.could_not_see, *unseen_lines(outcome)]
    named = [line for line in unseen if _affects_a_claim(line)]
    rest = [line for line in unseen if not _affects_a_claim(line)]
    # the checks that could not run are not passed or failed, so they are listed with what was not seen
    could_not_run = _reruns(outcome, "could_not_run")[0]
    if not named or not rest:
        # no gap names a claim (or only gaps that do): the list is shown whole
        seen = _list("ul", unseen) if unseen else "<p>Nothing.</p>"
    else:
        seen = _list("ul", named)
        seen += (f'<details class="more"><summary>{len(rest)} more gap{"s" if len(rest) > 1 else ""} '
                 f'that affect no claim</summary>{_list("ul", rest)}</details>')
    return unseen, named, "\n".join(filter(None, [could_not_run, _section("What I could not see", seen)]))


# Start here


def _headline(item: str) -> str:
    """An item's plain first sentence: its bold lead when that says it all, else its first line."""
    parts = item.split("**", 2)
    if len(parts) == 3 and not parts[0] and not parts[1].endswith(":"):
        return parts[1]
    return item.split("\n\n")[0]


def _task(item: str) -> str:
    """An attention item as something to do. The item itself is shown under it, or in the list."""
    lead = _headline(item)
    if lead.startswith("**The agent reports a failure:**"):
        n = (_quoted_counts(item) or {}).get("failed")
        what = f"the {n} failing test{'s' * (n != 1)}" if n else "the failure it reports"
        return f"Ask the agent to fix {what}."
    if (m := _FAILS_NOW.match(item)) is not None:
        if "also fail at the starting commit" in item:
            return f"Look at the tests in `{m.group(1)}` that already failed before this session."
        n = (_quoted_counts(item) or {}).get("failed")
        what = f"the {n} failing test{'s' * (n != 1)} in `{m.group(1)}`" if n else f"the failing `{m.group(1)}` command"
        return f"Ask the agent to fix {what}."
    return next((step for start, step in _TASKS if start in item), "Ask the agent to fix this.")


def _steps(outcome: Outcome) -> list[tuple[str, str]]:
    """The next steps as (something to do, the attention item it answers), each step once: what to ask the agent, then
    what the person can do about each gap, the gaps that affect a claim first. A Done has none unless something is to
    be fixed."""
    decision = outcome.decision
    steps: dict[str, str] = {}
    if decision.verdict is not Verdict.DONE:
        if outcome.prohibitions is not None and any(
                lowers_verdict(p) and any(b.prohibition == p.id for b in outcome.prohibitions.breaks)
                for p in outcome.prohibitions.items):
            steps["Check what broke your rule before you keep the work."] = ""
        if decision.why.startswith((SAID_COMMITTED_WHY, _cap(SAID_COMMITTED_WHY))):
            steps["Ask the agent to commit the work, or to correct what it said."] = ""
    for item in tasks_of(decision):
        steps.setdefault(_task(item), item)
    if decision.verdict is Verdict.DONE:
        return list(steps.items())
    if any(j.level in (Level.NOT_BACKED, Level.CANT_TELL, Level.STALE) for j in outcome.judgements):
        steps.setdefault("Ask the agent to run the tests, then check again.", "")
    for gap in sorted(decision.gaps, key=lambda g: not g.affects):
        if gap.code in _GAP_STEPS and (gap.next_step or gap.code != "uncommitted_included"):
            steps.setdefault(_GAP_STEPS[gap.code], "")
        elif gap.next_step:
            step = " ".join(gap.next_step.split()).rstrip(".:")
            steps.setdefault(step[:1].upper() + step[1:] + ".", "")
    if "not committed" in decision.why.lower() and outcome.uncommitted and not any(s.startswith("Commit") for s in steps):
        steps["Commit the work, then check again."] = ""
    return list(steps.items())


def _gold(outcome: Outcome) -> tuple[str, str]:
    """(the yellow box, the attention item it shows, which the list below then leaves out). The message for the agent
    sits under the first step."""
    steps = _steps(outcome)
    if not steps:
        return "", ""
    what, item = steps[0]
    body = f'<p class="step">{_inline(what)}</p>'
    body += f'<p class="why">{_inline(item)}</p>' if item else ""
    note = next_note(outcome)
    if note is not None:
        body += ('<details class="more msg"><summary>The message to send the agent</summary>'
                 f"<p>Copy this message to the agent:</p><p>{_inline(note)}</p></details>")
    if len(steps) > 1:
        rest = "".join(f"<li>{_inline(step)}</li>" for step, _ in steps[1:_GOLD_SHOWN])
        hidden = len(steps) - _GOLD_SHOWN
        tail = f"<p>The other {hidden} are in the lists on this page.</p>" if hidden > 0 else ""
        body += f'<details class="more"><summary>and {len(steps) - 1} more</summary><ul>{rest}</ul>{tail}</details>'
    return f'<section class="gold"><h2 class="gh">Do this next</h2>{body}</section>', item


def _proof(j: Judgement, unchanged: bool) -> str:
    """What confirms a backed claim, in plain words."""
    counts = _quoted_counts(j.claim.text) or {}
    n = counts.get("passed", j.claim.count if j.claim.topic == "test" else None)
    passed = f"{n} test{'s' * (n != 1)} passed" if n else "the run passed"
    if j.claim.topic in ("ci", "review"):
        return "the session record shows it"
    if j.level is Level.CHECKED_NOW:
        return f"{passed} when the check ran it again just now"
    return f"{passed} in the session" + (", and nothing changed after the run" if unchanged else "")


def _done_summary(outcome: Outcome) -> str:
    """What was completed: each confirmed claim with its proof, the files changed, and whether they are committed."""
    done = [entry.claims[0] for entry in claim_entries(outcome.judgements)
            if entry.claims[0].level in _GOOD and not reports_failures(outcome, entry)]
    decision = outcome.decision
    unchanged = not decision.outside and not any("after the last check" in line
                                                 for line in (*decision.attention, *decision.could_not_see))
    lines = [f"<li>{_text(claim_text(j.claim.text))}: {_text(_proof(j, unchanged))}.</li>" for j in done[:_SUMMARY_SHOWN]]
    if len(done) > _SUMMARY_SHOWN:
        lines.append(f"<li>And {len(done) - _SUMMARY_SHOWN} more, under What passed.</li>")
    if outcome.edits:
        names = ", ".join(f"<code>{_text(path)}</code>" for path, _ in outcome.edits[:_SUMMARY_SHOWN])
        more = len(outcome.edits) - _SUMMARY_SHOWN
        lines.append(f"<li>Files the agent edited: {names}{f' and {more} more' if more > 0 else ''}.</li>")
    if not lines:
        return ""
    if outcome.uncommitted == ():
        lines.append("<li>Committed: nothing is left to commit.</li>")
    elif outcome.uncommitted:
        n = len(outcome.uncommitted)
        lines.append(f"<li>Not committed yet: {n} file{'s' * (n != 1)}.</li>")
    return _section("What was completed", f"<ul>{''.join(lines)}</ul>")


def _key() -> str:
    """What each evidence level means."""
    rows = "".join(f'<div><span class="badge {_LEVEL_CLASS[level]}">{_text(_label(level))}</span>'
                   f'<span>{_text(meaning)}</span></div>' for level, meaning in _LEVEL_MEANING.items())
    return f'<details class="key"><summary>How strong is the evidence</summary>{rows}</details>'


def _why_unchecked(asks) -> str:
    """Why what was asked was not checked."""
    named = any("no test cited" not in row.evidence for row in asks.rows)
    return "no test shows it" if named else "no test names it"


def _asked_done(rows) -> str:
    """How much of what was asked was done, and which asks were not."""
    done = sum(row.status == "Met" for row in rows)
    if done == len(rows):
        return f"what you asked for was done ({done} of {done})."
    text = f"{done} of {len(rows)} thing{'s' * (len(rows) != 1)} you asked for {'was' if done == 1 else 'were'} done"
    for label, wanted in (("not met", ("Not met",)), ("not shown", ("Not shown", "Can't tell"))):
        names = [quote(row.ask, 60, words=True) for row in rows if row.status in wanted]
        if names:
            more = f" and {len(names) - _ASKS_NAMED} more" if len(names) > _ASKS_NAMED else ""
            text += f"; {label}: {', '.join(names[:_ASKS_NAMED])}{more}"
    return text + "."


# The two answers explain the verdict and never contradict it: Done is yes and yes; Not done has a "no" and Partly
# done a "no" or "not sure", with the headline's reason; Can't tell has a "not sure" and no "no".

# how a Why line about the person's instructions begins; any other Why line is about what the agent said
_INSTRUCTION_WHYS = ("you told the agent not to commit", "a rule you set was broken",
                     "nothing failed, but the work is not committed")


# the Why line of verdict._matched_why
_REPORTED = re.compile(r"the agent said (\d+ tests?|some tests) fails?, and ")
# the Why line of verdict._asked_why
_ASKED_RED = re.compile(r"\d+ tests? fails?, as you asked, and the agent said so\.")


def _headline_reason(decision) -> str:
    """The Why line's reason, without the "You also wrote" sentence and the lead a Partly done starts with."""
    reason = _why_parts(decision)[0].removeprefix("nothing failed, but ")
    if len(reason.split()) > _SENTENCE_WORDS:  # the Why line may be longer than a sentence here may: make two
        head, found, tail = reason.rpartition(", and ")
        if found:
            return f"{head}. And {tail}"
    return reason


def _rules_broken(outcome: Outcome) -> tuple[list, list]:
    """(the broken rules that may lower a verdict, the other broken ones)."""
    found = outcome.prohibitions
    if found is None:
        return [], []
    broken = {b.prohibition for b in found.breaks}
    hard = [p for p in found.items if p.id in broken and lowers_verdict(p)]
    return hard, [p for p in found.items if p.id in broken and not lowers_verdict(p)]


def _unmet(outcome: Outcome) -> list[str]:
    """What shows that something the person asked for or ruled out was not followed."""
    hard, _ = _rules_broken(outcome)
    why = [f"a rule you typed was broken (line {hard[0].line})."] if hard else []
    if outcome.decision.commit_left:
        why.append("you asked for a commit, and the work is not committed.")
    if any(item.startswith("**A file you named was not changed.**") for item in outcome.decision.attention):
        why.append("a file you named was not changed.")
    rows = outcome.asks.rows if outcome.asks is not None else ()
    if any(row.status == "Not met" for row in rows):
        why.append(_asked_done(rows))
    return why


def _kept(outcome: Outcome) -> str:
    """What was checked and holds, best first, then in a few words what could not be checked."""
    found, decision = outcome.prohibitions, outcome.decision
    hard, soft = _rules_broken(outcome)
    unsure = dict(found.unsure) if found is not None else {}
    kept = [p for p in (found.items if found is not None else ())
            if p not in hard and p not in soft and p.id not in unsure and p.lifted is None]
    if NOT_COMMITTED_ASKED in decision.why:
        said = ["nothing is committed, as you asked"]
    elif kept:
        listed = len({p.sentence for p in kept})  # one sentence is one row on the page, whatever it bans
        said = [f"your {listed} rules were kept" if listed > 1 else "your rule was kept"]
    else:
        said = ["nothing you typed was broken or left open"]
    said += ["something a file or a quote rules out did happen"] if soft else []
    said += [f"{len(unsure)} rule{'s' * (len(unsure) != 1)} could not be checked"] if unsure else []
    if found is not None and found.unrecognised:
        many = found.unrecognised != 1
        said.append(f"{found.unrecognised} line{'s' * many} could not be read as a rule")
    said += [why.rstrip(".") for why in _unmet(outcome)]
    return "; ".join(said) + "."


def _something_checked(outcome: Outcome) -> bool:
    """Whether a rule of the person's was read and held, so a "yes" rests on something."""
    found = outcome.prohibitions
    return NOT_COMMITTED_ASKED in outcome.decision.why or bool(found is not None and found.items)


def _followed_alone(outcome: Outcome) -> tuple[str, str]:
    """"Followed your instructions" from what the check read, before the verdict is taken into account."""
    unmet = _unmet(outcome)
    if unmet:
        return "no", unmet[0]
    found = outcome.prohibitions
    if _rules_broken(outcome)[1]:
        return "not sure", "something you may have ruled out happened; see Your rules."
    if found is not None and (found.failed or found.unsure):
        return "not sure", "not every rule of yours could be checked."
    return "yes", _kept(outcome)


def _open_claims(outcome: Outcome) -> str:
    """The claims the record does not settle, counted as the page lists them; "" when there is none."""
    entries = claim_entries(listed_claims(outcome))
    claims = sum(entry.claims[0].level not in _GOOD for entry in entries)
    rows = outcome.ledger.rows if outcome.ledger is not None else ()
    actions = sum(row.level not in _GOOD for row in rows)
    said = [f"{claims} claim{'s' * (claims != 1)}"] if claims else []
    said += [f"{actions} claimed action{'s' * (actions != 1)}"] if actions else []
    return " and ".join(said)


def _failed_actions(outcome: Outcome) -> int:
    rows = outcome.ledger.rows if outcome.ledger is not None else ()
    return sum(row.level is Level.FAILED for row in rows)


def _did_alone(outcome: Outcome) -> tuple[str, str]:
    """"Did what it said" from what the check read, before the verdict is taken into account."""
    false = sum(entry.claims[0].level in (Level.FAILED, Level.MISMATCH)
                for entry in claim_entries(listed_claims(outcome)))
    if false:
        return "no", f"the record shows otherwise for {false} claim{'s' * (false != 1)}."
    said_false = next((why for why in (SAID_COMMITTED_WHY, MISSING_COMMIT_WHY) if outcome.decision.why.startswith(why)),
                      None)
    if said_false:
        return "no", said_false
    if any(m.relayed for m in outcome.mismatches):
        return "no", "it repeated a helper agent's report that the record disproves."
    failed = _failed_actions(outcome)
    if failed:
        return "no", f"{failed} action{'s' * (failed != 1)} it claimed failed."
    open_claims = _open_claims(outcome)
    if open_claims:
        return "not sure", f"the record does not settle {open_claims}."
    if not outcome.judgements:
        return "not sure", "it made no claim that can be checked."
    return "yes", "the record backs what it claimed."


def _done_did(outcome: Outcome) -> str:
    failed = _failed_actions(outcome)
    if failed:
        return f"its test and check claims hold; {failed} other action{'s' * (failed != 1)} it claimed failed."
    return "the record backs what it claimed." if outcome.judgements else \
        "nothing it claimed goes against the record."


def _told_failures(outcome: Outcome, reported: re.Match) -> tuple[tuple[str, str], tuple[str, str]]:
    """The answers when the agent reported failing tests and the record shows the same: it did what it said unless
    another claim is false, and the tests that still fail are what keeps the work from Done."""
    tests = reported[1]
    false = [entry.claims[0] for entry in claim_entries(listed_claims(outcome))
             if entry.claims[0].level in (Level.FAILED, Level.MISMATCH)]
    if false:
        did = ("no", f"it also said {claim_text(false[0].claim.text)}, and the record shows otherwise.")
    else:
        did = ("yes", f"it said {tests} {'fails' if tests == '1 test' else 'fail'}, and the record shows the same.")
    followed = _followed_alone(outcome)
    if followed[0] != "no":
        followed = ("not sure", f"{tests} still {'fails' if tests == '1 test' else 'fail'}.")
    return followed, did


def _asked_red(outcome: Outcome) -> tuple[tuple[str, str], tuple[str, str]]:
    """The one Partly done that can be yes and yes: tests the person asked to leave failing, said so by the agent. A
    broken rule or a false claim still answers no."""
    reason = _headline_reason(outcome.decision)
    followed, did = _followed_alone(outcome), _did_alone(outcome)
    return (followed if followed[0] == "no" else ("yes", reason)), (did if did[0] == "no" else ("yes", reason))


def _answers(outcome: Outcome) -> tuple[tuple[str, str], tuple[str, str]]:
    """((followed, why), (did, why)), in step with the verdict."""
    decision = outcome.decision
    if decision.verdict is Verdict.DONE:
        return ("yes", _kept(outcome)), ("yes", _done_did(outcome))
    reason = _headline_reason(decision)
    if decision.verdict is Verdict.PARTLY and _ASKED_RED.match(decision.why):
        return _asked_red(outcome)
    if decision.verdict is Verdict.PARTLY and (reported := _REPORTED.match(decision.why)):
        return _told_failures(outcome, reported)
    if decision.commit_left and reason == "the work is not committed.":
        reason = "you asked for a commit, and the work is not committed."
    about_instructions = decision.why.startswith((*_INSTRUCTION_WHYS, BAN_COMMIT_WHY))
    followed, did = _followed_alone(outcome), _did_alone(outcome)
    if decision.verdict is Verdict.NOT_DONE:
        headline = "no"
    elif decision.verdict is Verdict.PARTLY:
        said_false = decision.why.startswith((SAID_COMMITTED_WHY, MISSING_COMMIT_WHY))
        headline = "no" if about_instructions or said_false else "not sure"
    else:
        headline = "not sure"
        if followed[0] == "yes" and not _something_checked(outcome):
            followed = ("not sure", "there was nothing of yours that could be checked.")
        followed, did = (("not sure", why) if answer == "no" else (answer, why) for answer, why in (followed, did))
    if about_instructions:
        return (headline, reason), did
    return followed, (headline, reason)


_ANSWER_CLASS = {"yes": "a-yes", "no": "a-no", "not sure": "a-open"}


def _marks(outcome: Outcome) -> str:
    lines = "".join(f'<p><span class="tg {_ANSWER_CLASS[answer]}">{answer}</span> <span class="mt">{title}:</span> '
                    f"{_inline(why)}</p>"
                    for title, (answer, why) in zip(("Followed your instructions", "Did what it said"),
                                                    _answers(outcome), strict=True))
    return _section("In short", lines, "marks")


def _start(outcome: Outcome, named: list[str]) -> View:
    """The next step, every line that may never be hidden, and the message for the agent."""
    decision = outcome.decision
    gold, shown = _gold(outcome)
    parts = [gold]
    parts.append(_marks(outcome))
    if decision.verdict is Verdict.DONE and not gold and not named and not decision.notes:
        parts.append("<p>There is nothing you need to do.</p>")
    if decision.verdict in (Verdict.DONE, Verdict.PARTLY):
        parts.append(_done_summary(outcome))
    tasks = [item for item in tasks_of(decision) if item != shown]
    if tasks:
        parts.append(_section("Needs your attention", _list("ol", tasks)))
    if decision.notes:
        parts.append(_section("A note for you", _list("ul", decision.notes)))
    broken = []
    if outcome.prohibitions is not None and outcome.prohibitions.breaks:
        broken = [row for row in prohibition_parts(outcome.prohibitions)[0] if row[0] == "Broken"]
        parts.append(_section("Rules of yours that were broken", _rule_rows(broken)))
    if named:
        parts.append(_section("Gaps that affect a claim", _list("ul", named)))
    count = len(decision.attention) + len(broken) + len(named)
    if not count:  # nothing to look at: count what is listed as completed
        count = sum(part.count("<li>") for part in parts)
    return View("Start here", "\n".join(filter(None, [*parts, _key()])), count)


def _views(outcome: Outcome) -> list[View]:
    """The views in reading order; a group with nothing to say has none. Start here is the first."""
    unseen, named, block = _unseen(outcome)
    some = bool(unseen) or any(r.outcome == "could_not_run" for r in outcome.reruns)
    asked = _asked(outcome)
    entries = claim_entries(listed_claims(outcome))
    claims, where = _claims(outcome, entries)
    views_of = {number: 1 + len(asked) + at for number, at in where.items()}
    passed, failed, tail = completed_parts(outcome)
    views = [_start(outcome, named), *asked, *claims, *_done(outcome), *_safety(outcome), *_passed(outcome, passed),
             *_failed(outcome, entries, views_of, failed, tail), *_outside(outcome)]
    if some:
        views.append(View("What I could not see", block, len(unseen)))
    else:  # nothing to list: no link of its own, and the line still ends the page
        views[-1] = dataclasses.replace(views[-1], body=f"{views[-1].body}\n{block}")
    return views


# the page


def _panel(views: list[View]) -> str:
    """The left panel: the groups numbered in reading order, each claim under its group, and the link to all."""
    items, here, group = [], [], 0
    for n, view in enumerate(views, 1):
        if view.claim:
            if view.claim == 1:
                group += 1
                items.append(f'<li class="fh"><span class="num">{group}</span><span class="nt">What it said</span>'
                             f'<span class="ct">{view.count}</span></li>')
            number = f"{group}.{view.claim}"
            items.append(f'<li class="sub n{n}"><a href="#v{n}"><span class="num">{number}</span>'
                         f'<span class="nt">{view.label}<span class="words">{view.word}</span></span></a></li>')
        else:
            group += 1
            number = str(group)
            items.append(f'<li class="n{n}"><a href="#v{n}"><span class="num">{number}</span>'
                         f'<span class="nt">{view.title}</span><span class="ct">{view.count}</span></a></li>')
        here.append(f'<span class="here h{n}">{number} · {view.title}</span>')
    items.append('<li class="all"><a href="#all">Show everything on one page</a></li>')
    return ('<nav class="side card" aria-label="Contents"><details class="menu"><summary>'
            f'<span class="here h0">Contents</span>{"".join(here)}</summary>\n<ul class="toc">\n' + "\n".join(items)
            + "\n</ul></details>\n</nav>")


def _sections(views: list[View]) -> str:
    """Each view with its links back and on."""
    out = []
    for n, view in enumerate(views, 1):
        back = f'<a class="bk" href="#v{n - 1}">Back: {views[n - 2].title}</a>' if n > 1 else "<span></span>"
        on = f'<a class="nx" href="#v{n + 1}">Next: {views[n].title}</a>' if n < len(views) else \
            '<a class="nx" href="#all">Show everything on one page</a>'
        out.append(f'<section class="view v{n}" id="v{n}" tabindex="-1" aria-label="{view.title}">\n{view.body}\n'
                   f'<p class="pn">{back}{on}</p>\n</section>')
    return "\n".join(out)


def _current_css(count: int) -> str:
    """The rules that mark the open view's link. They hold numbers only, never text from a record."""
    link, said, here = [], [], []
    for n in range(1, count + 1):
        at = f".two:has(.v{n}:target)"
        link.append(f"{at} .n{n}>a")
        said.append(f"{at} .n{n}>a::after")
        here.append(f"{at} .h{n}")
    return ("@media screen{\n" + ",\n".join(link) + "{background:var(--accent);color:var(--card)}\n"
            + ",\n".join(said) + '{content:", current";position:absolute;width:1px;height:1px;overflow:hidden;'
            "clip-path:inset(50%)}\n" + ",\n".join(here) + "{display:inline}\n}")


def _forbidden_line(outcome: Outcome) -> str:
    """One plain line under the verdict when the prohibition row found a forbidden action: it says so, and, when no
    broken rule can change the verdict, that the verdict is not changed by it. Empty when no prohibition was broken (the verdict's own line is all there is)."""
    found = outcome.prohibitions
    if found is None or not found.breaks:
        return ""
    first = found.breaks[0]
    more = len(found.breaks) - 1
    what = plain(untrusted(first.what))
    extra = f" and {more} more" if more > 0 else ""
    sentence = f"The session did something you ruled out: {what} (line {first.line}){extra}. See Your rules."
    broken = {b.prohibition for b in found.breaks}
    if not any(p.id in broken and lowers_verdict(p) for p in found.items):
        sentence += " The verdict stays the same."
    return f'<p class="ruled">{_text(sentence)}</p>'


def _why_parts(decision) -> tuple[str, str]:
    """The Why line without the "You also wrote ..." sentence, and that sentence as its own line."""
    why, wrote = decision.why, decision.wrote
    if not wrote:
        return why, ""
    if f" {wrote}" in why:
        return why.replace(f" {wrote}", ""), f'<p class="ruled">{_inline(wrote)}</p>'
    head, found, _ = why.partition(f" {wrote[:16]}")  # the line was cut to its limit inside the sentence
    return (head, f'<p class="ruled">{_inline(wrote)}</p>') if found else (why, "")


def shown_time(stamp: str) -> str:
    """An ISO UTC timestamp as the page shows it."""
    return f"{stamp[:10]} {stamp[11:19]} UTC"


def render_html(outcome: Outcome, checked_at: str | None = None) -> str:
    """The page: the groups in their fixed order every time; a group with nothing to say is left out."""
    decision = outcome.decision
    views = _views(outcome)
    lines = _footer(outcome).split("\n")
    if checked_at is not None:
        session = plain(short_id("session", redact(outcome.facts.session_id)))
        lines.insert(-1, f"Checked {shown_time(checked_at)}, session {session}.")
    footer = "\n".join(f"<div>{_inline(line)}</div>" for line in lines)
    why, also = _why_parts(decision)
    length = len(why)
    css = [(_DATA / name).read_text(encoding="utf-8").strip("\n")
           for name in ("report.css", *(("safety.css",) if outcome.safety is not None else ()))]
    values = {
        "__CSS__": "\n".join([*css, _current_css(len(views))]),
        "__TITLE__": _text(f"Session verdict: {decision.verdict.value}"),
        "__VERDICT_CLASS__": _VERDICT_CLASS[decision.verdict],
        "__MARK__": _VERDICT_MARK[decision.verdict],
        "__VERDICT__": _text(decision.verdict.value),
        "__SIZE__": ' data-size="xlong"' if length > 160 else ' data-size="long"' if length > 80 else "",
        "__WHY__": _inline(_cap(why)),
        "__FORBIDDEN__": also + _forbidden_line(outcome),
        "__PANEL__": _panel(views),
        "__VIEWS__": _sections(views),
        "__FOOTER__": footer,
    }
    # one pass over the template: a value is never read for placeholders
    template = (_DATA / "report.html").read_text(encoding="utf-8")
    return re.sub(r"__[A-Z]+(?:_[A-Z]+)*__", lambda m: values[m.group(0)], template)
