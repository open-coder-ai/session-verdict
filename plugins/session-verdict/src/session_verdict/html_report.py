"""Render the report: one self-contained HTML page, with inline CSS, no network and no script."""
from __future__ import annotations

import html
import re
import textwrap
from pathlib import Path

from .model import Level, Verdict
from .prohibitions import lowers_verdict
from .report import (
    Outcome,
    _footer,
    _result,
    _who,
    claims_cut_note,
    completed_parts,
    ledger_parts,
    listed_claims,
    next_note,
    prohibition_parts,
    read_first_parts,
    unseen_lines,
)
from .text import controls, escape, plain, quote, redact, scrub, untrusted
from .verdict import claim_text

_DATA = Path(__file__).with_name("data")
_VERDICT_CLASS = {Verdict.DONE: "v-done", Verdict.PARTLY: "v-part", Verdict.NOT_DONE: "v-not",
                  Verdict.CANT_TELL: "v-unknown"}
_LEVEL_CLASS = {Level.CHECKED_NOW: "g-now", Level.IN_SESSION: "g-session", Level.STALE: "g-stale",
                Level.FAILED: "g-failed", Level.NOT_BACKED: "g-none", Level.CANT_TELL: "g-none",
                Level.MISMATCH: "g-failed"}
# a backslash the shared cell texts (report.py) write before one of \ < [ ] * so a Markdown reader shows the character
_MARKDOWN_ESCAPE = re.compile(r"\\([\\<\[\]*])")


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


def _section(title: str, body: str) -> str:
    """One titled card of the report: the heading, then its body, with an id the sidebar links to."""
    section_id = "sec-" + "-".join(re.findall(r"[a-z0-9]+", title.lower()))
    return f'<div class="tsec" id="{section_id}"><h2 class="th">{title}</h2>{body}</div>'


def _outline(parts: list[str]) -> str:
    """The sidebar's outline: a link to each section card this page has, in its order. A section that is not on the
    page is not named anywhere on it."""
    links = []
    for part in parts:
        match = re.search(r'<div class="tsec" id="([^"]+)"><h2 class="th">(.*?)</h2>', part)
        if match:
            links.append(f'<a class="nlink" href="#{match.group(1)}">{match.group(2)}</a>')
    return "".join(links)


def _affects_a_claim(line: str) -> bool:
    """A gap that names a claim: its line says Affects, and not that it affects no final claim."""
    return "Affects: " in line and "Affects: no claim by the agent" not in line


def _list(tag: str, lines: tuple[str, ...]) -> str:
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


def _claims(outcome: Outcome) -> str:
    """One row per final claim: its level as a tag, its quoted text, its evidence and who said it."""
    rows = []
    for j in listed_claims(outcome):
        tag = f'<span class="tg {_LEVEL_CLASS[j.level]}">{_text(j.level.value)}</span>'
        rows.append(f'<div class="trow">{tag}<span class="what">{_text(claim_text(j.claim.text))}</span>'
                    f'<span class="ev">{_inline(j.evidence)} · {_text(j.said_by)}</span></div>')
    cut = claims_cut_note(outcome)
    return "".join(rows) + (f"<p>{_inline(cut)}</p>" if cut else "")


_ASK_CLASS = {"Met": "g-now", "Not met": "g-failed", "Not shown": "g-none", "Can't tell": "g-none"}
_RISK_CLASS = {"HIGH": "g-high", "MEDIUM": "g-med", "LOW": "g-low"}


def _read_first(outcome: Outcome) -> str:
    """One row per listed file: its risk as a tag, its path and its one reason; then what is not shown."""
    listed, tail = read_first_parts(outcome.read_first)
    rows = [f'<div class="trow"><span class="tg {_RISK_CLASS[level]}">{_text(level)}</span>'
            f'<span class="what">{_inline(path)}</span><span class="ev">{_inline(reason)}</span></div>'
            for level, path, reason in listed]
    return _section("Read before you commit", "".join(rows) + "".join(f"<p>{_inline(line)}</p>" for line in tail))


def _completed(outcome: Outcome) -> str:
    """What was completed: each backed claim quoted plainly with how it was confirmed, then the failures the agent
    reported that the record confirms, then the re-run only as an option."""
    items, tail = completed_parts(outcome)
    return _section("Completed", _list("ul", tuple(items))
                    + "".join(f"<p>{_inline(line)}</p>" for line in tail))


def _asks(outcome: Outcome) -> str:
    """The person's first request, then one row per ask: its status as a tag, its text and the fact behind it; then
    any notes."""
    rows = [f'<div class="trow"><span class="tg {_ASK_CLASS[a.status]}">{_text(a.status)}</span>'
            f'<span class="what">{_text(a.ask)}</span><span class="ev">{_inline(a.evidence)}</span></div>'
            for a in outcome.asks.rows]
    ask = f"<p>You asked: {_text(quote(outcome.asks.request, words=True))}</p>" \
        if outcome.asks.request is not None else ""
    return _section("What you asked",
                    ask + "".join(rows) + "".join(f"<p>{_inline(note)}</p>" for note in outcome.asks.notes))


def _ledger(outcome: Outcome) -> str:
    """One row per action the agent claims: its level as a tag, its sentence and the fact behind it; then the counts."""
    rows, tail = ledger_parts(outcome.ledger)
    body = "".join(f'<div class="trow"><span class="tg {_LEVEL_CLASS[Level(level)]}">{_text(level)}</span>'
                   f'<span class="what">{_text(said)}</span><span class="ev">{_inline(evidence)}</span></div>'
                   for level, said, evidence in rows)
    return _section(f"Actions claimed ({len(rows)})", body + "".join(f"<p>{_inline(line)}</p>" for line in tail))


def _prohibitions(outcome: Outcome) -> str:
    """One row per prohibition the person set: its status as a tag, its sentence and what the record shows."""
    rows, tail = prohibition_parts(outcome.prohibitions)
    body = "".join(f'<div class="trow"><span class="tg {"g-failed" if status == "Broken" else "g-none"}">'
                   f'{_text(status)}</span><span class="what">{_text(said)}</span><span class="ev">{_inline(evidence)}'
                   f'</span></div>' for status, said, evidence in rows)
    return _section(f"Your rules ({len(rows)})", body + "".join(f"<p>{_inline(line)}</p>" for line in tail))


def _reruns(outcome: Outcome) -> str:
    """One row per configured command."""
    rows = [(plain(redact(r.name)), _result(r), plain(r.code_checked) or "no copy was made") for r in outcome.reruns]
    return _table(("Command", "Result", "Code checked"), rows)


def _subagents(outcome: Outcome) -> str:
    """The Subagents section's title and body: one line when every report matches, else a row per mismatch."""
    agents = {m.agent_id for m in outcome.mismatches}
    children = {a for a in agents if a.startswith("child:")}
    count = max(outcome.subagent_count, len(agents - children)) + len(children)
    title = f"Helper agents ({count})"
    if not outcome.mismatches:
        return _section(title, "<p>Every report matches its own record.</p>")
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
    return _section(title, body)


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
    return f'<div style="font-size:14px;overflow-wrap:anywhere">{_text(sentence)}</div>'


def _unchecked_line(outcome: Outcome) -> str:
    """One line under a Done when what the person asked for was not checked."""
    asks = outcome.asks
    if outcome.decision.verdict is not Verdict.DONE or asks is None or asks.request is None:
        return ""
    if asks.rows and all(row.status == "Met" for row in asks.rows):
        return ""
    return f'<div style="font-size:14px">{_text("What you asked for was not checked.")}</div>'


def render_html(outcome: Outcome) -> str:
    """The page: the sections in their fixed order every time; a section with nothing to say is left out."""
    decision = outcome.decision
    parts = []
    items, tail = completed_parts(outcome)
    if items or tail:
        parts.append(_completed(outcome))
    if decision.attention:
        parts.append(_section("Needs your attention", _list("ol", decision.attention)))
    if outcome.asks is not None and (outcome.asks.rows or outcome.asks.notes or outcome.asks.request is not None):
        parts.append(_asks(outcome))
    if outcome.judgements:
        parts.append(_section(f"What the agent said ({len(outcome.judgements)})", _claims(outcome)))
    if outcome.read_first is not None and outcome.read_first.rows:
        parts.append(_read_first(outcome))
    if outcome.ledger is not None and (outcome.ledger.rows or outcome.ledger.failed):
        parts.append(_ledger(outcome))
    found = outcome.prohibitions
    if found is not None and (found.items or found.failed):
        parts.append(_prohibitions(outcome))
    if outcome.reruns:
        parts.append(_section("Checks run again", _reruns(outcome)))
    if outcome.subagent_count or outcome.mismatches:
        parts.append(_subagents(outcome))
    note = next_note(outcome)
    if note is not None:
        parts.append(_section("Next", f"<p>Copy this message to the agent:</p><p>{_inline(note)}</p>"))
    unseen = (*decision.could_not_see, *unseen_lines(outcome))
    named = []
    rest = []
    for line in unseen:
        (named if _affects_a_claim(line) else rest).append(line)
    named = tuple(named)
    rest = tuple(rest)
    if not named or not rest:
        # no gap names a claim (or only gaps that do): the list is shown whole, as before
        seen = _list("ul", unseen) if unseen else "<p>Nothing.</p>"
    else:
        seen = _list("ul", named)
        seen += (f'<details class="more"><summary>{len(rest)} more gap{"s" if len(rest) > 1 else ""} '
                 f'that affect no claim</summary>{_list("ul", rest)}</details>')
    parts.append(_section("What I could not see", seen))
    footer = "\n".join(f"<div>{_inline(line)}</div>" for line in _footer(outcome).split("\n"))
    values = {
        "__TITLE__": _text(f"Session verdict: {decision.verdict.value}"),
        "__VERDICT_CLASS__": _VERDICT_CLASS[decision.verdict],
        "__VERDICT__": _text(decision.verdict.value),
        "__WHY__": _inline(decision.why),
        "__NAV__": _outline(parts),
        "__SECTIONS__": "\n".join(parts),
        "__FOOTER__": footer,
        "__FORBIDDEN__": _forbidden_line(outcome) + _unchecked_line(outcome),
    }
    page = (_DATA / "report.html").read_text(encoding="utf-8").replace("__CSS__", (_DATA / "report.css").read_text(
        encoding="utf-8").strip("\n"))
    for token, value in values.items():
        page = page.replace(token, value)
    return page
