"""What the report shows: the outcome of a run, the Next line, the footer and the cell texts the page is made of."""
from __future__ import annotations

import json
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .actions import Ledger
from .asks import Asks
from .judge import Admitted
from .judge_text import _quoted_counts
from .model import Judgement, Level, Mismatch, RerunResult, Verdict
from .prohibitions import Prohibitions
from .risk import ReadFirst, shown
from .safety import DATA as _SAFETY
from .safety import Safety
from .text import inline, plain, redact, scrub, short_id, unmark, untrusted
from .verdict import Decision, claim_text

SCHEMA = 1
MADE_BY = f"Made by Session verdict {__version__}"  # the report's foot and the last printed line
_NEXT = json.loads((Path(__file__).with_name("data") / "next.json").read_text(encoding="utf-8"))
_TEST_GROUPS = tuple(json.loads((Path(__file__).with_name("data") / "scopes.json").read_text(encoding="utf-8"))["words"])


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
    base_recorded_at: str | None = None  # the hook's time, when the base is the recorded one
    base_late: str | None = None  # the record's source when it was not `startup`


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
    ledger: Ledger | None = None
    prohibitions: Prohibitions | None = None
    commands: str | None = None  # where the re-run commands came from, as one sentence; None when nothing was re-run
    rerun_asked: bool = True  # False when the check read the record only: nothing was executed, no copy made
    safety: Safety | None = None  # what touched safety; it has no effect on a verdict
    admitted: tuple[Admitted, ...] = ()  # the failures the final report admits, with what the record says of them
    edits: tuple[tuple[str, int], ...] = ()  # (file, times) the agent's recorded edit tools wrote, for the page only
    uncommitted: tuple[str, ...] | None = None  # files not committed, for the page only; None when git was not asked


_DROPPED = (("claims", "claims"), ("judgements", "judgements"), ("reruns", "re-runs"), ("mismatches", "mismatches"))


def truncation_note(cut: dict, limit: int, kept: int, total: int) -> str:
    """The footer's note for a record cut to the byte limit: what was left out, not only the events kept.

    `cut` is the record's own `truncated` object. A cut of events (and gaps) alone keeps its short wording; when whole
    sections were dropped the note names them, since "8 of 8 events" would read as nothing lost.
    """
    gaps = f", {cut['gaps_kept']} of {cut['gaps_total']} gaps" if "gaps_total" in cut else ""
    dropped = cut.get("sections_dropped") or {}
    left = [label for key, label in _DROPPED if dropped.get(key)]
    if not left:
        return f" (cut to {kept} of {total} events{gaps}: over the {limit}-byte limit)"
    names = ", ".join(left[:-1]) + (" and " if len(left) > 1 else "") + left[-1]
    return f" (over the {limit}-byte limit: {names} left out; {kept} of {total} events{gaps} kept)"


# the order past the cap: what needs a look first, so a failed claim is never the one left out
_WORST_FIRST = (Level.FAILED, Level.MISMATCH, Level.STALE, Level.NOT_BACKED, Level.CANT_TELL, Level.IN_SESSION,
                Level.CHECKED_NOW)


def listed_claims(outcome: Outcome) -> tuple[Judgement, ...]:
    """The final claims the page lists: all of them up to `max_claim_rows`, in the order said; past that cap the worst
    levels first (Failed, Mismatch, Stale, Not backed, ...), each level in the order said, so the page does not grow
    with the claims and no failed claim is left out while a better one is listed."""
    cap = _NEXT["max_claim_rows"]
    if len(outcome.judgements) <= cap:
        return outcome.judgements
    rank = {level: i for i, level in enumerate(_WORST_FIRST)}
    return tuple(sorted(outcome.judgements, key=lambda j: rank.get(j.level, len(rank))))[:cap]


def _unlisted_levels(outcome: Outcome) -> str:
    """The claims not listed, counted by level, worst first: `3 Failed and 797 Checked now`."""
    shown = list(listed_claims(outcome))
    counts: dict[Level, int] = {}
    listed = {id(j) for j in shown}
    for j in outcome.judgements:
        if id(j) not in listed:
            counts[j.level] = counts.get(j.level, 0) + 1
    parts = [f"{counts[level]} {level.value}" for level in _WORST_FIRST if level in counts]
    return ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1]


def claims_cut_note(outcome: Outcome) -> str | None:
    """The sentence after the claim rows when some are not listed, else None."""
    total, shown = len(outcome.judgements), len(listed_claims(outcome))
    if total == shown:
        return None
    return _NEXT["claims_cut_note"].format(n=total - shown, shown=shown, total=total,
                                           levels=_unlisted_levels(outcome))


def unseen_lines(outcome: Outcome) -> list[str]:
    """Lines for What I could not see that the verdict's own list does not hold: the claims that are not listed and
    the asks section's notes about the re-run's own words. (The asks that were not checked belong to the verdict's
    own list, verdict._could_not_see: SV-FIX-JUDGE.)"""
    out = []
    found = outcome.prohibitions
    if found is not None and not found.items and not found.failed and found.unrecognised:
        many = found.unrecognised != 1
        out.append(f"{found.unrecognised} sentence{'s' * many} that may be a rule {'were' if many else 'was'} not "
                   "understood or checked.")
    total, shown = len(outcome.judgements), len(listed_claims(outcome))
    if total > shown:
        out.append(_NEXT["claims_cut_unseen"].format(n=total - shown, shown=shown, total=total,
                                                     levels=_unlisted_levels(outcome)))
    if outcome.asks is not None:
        out += outcome.asks.unseen
    return out


_HOW = {Level.IN_SESSION: "confirmed from the session record", Level.CHECKED_NOW: "checked now"}


@dataclass(frozen=True)
class Entry:
    """Claims the page shows as one: the same topic, scope and test group, the same counts, level and evidence event.

    Display only: the verdict and record.json keep every claim. conflicts holds the numbers (from 1) of the entries
    whose counts for the same run differ from this one's.
    """

    claims: tuple[Judgement, ...]
    conflicts: tuple[int, ...] = ()


def _words(j: Judgement) -> str:
    return " ".join(unmark(j.claim.text).split())


def _counts_of(j: Judgement) -> dict[str, int]:
    counts = dict(_quoted_counts(j.claim.text) or {})
    if j.claim.count is not None:
        counts["claimed"] = j.claim.count
    return counts


def _groups_named(j: Judgement) -> tuple[str, ...]:
    """The test groups the claim names (integration, unit, ...): "the integration tests" are not "all tests"."""
    said = j.claim.text.casefold()
    return tuple(word for word in _TEST_GROUPS if word in said)


def _entry_key(j: Judgement) -> tuple:
    if j.evidence_seq is None:  # no evidence event: only the very same sentence is one entry
        return (j.claim.topic, _words(j), j.level, j.evidence, j.said_by)
    return (j.claim.topic, j.claim.scope, _groups_named(j), tuple(sorted(_counts_of(j).items())), j.claim.exact, j.level,
            j.evidence_seq)


def claim_entries(judgements: tuple[Judgement, ...]) -> tuple[Entry, ...]:
    """The claims as entries, in the order first said."""
    grouped: dict[tuple, list[Judgement]] = {}
    for j in judgements:
        grouped.setdefault(_entry_key(j), []).append(j)
    groups = list(grouped.values())
    runs: dict[tuple, list[int]] = {}
    for number, group in enumerate(groups, 1):
        if group[0].evidence_seq is not None:
            runs.setdefault((group[0].claim.topic, group[0].evidence_seq), []).append(number)

    def differs(a: int, b: int) -> bool:
        one, two = _counts_of(groups[a - 1][0]), _counts_of(groups[b - 1][0])
        return any(one[k] != two[k] for k in one.keys() & two.keys())

    conflicts = {n: tuple(m for m in same if m != n and differs(n, m)) for same in runs.values() for n in same}
    return tuple(Entry(tuple(group), conflicts.get(n, ())) for n, group in enumerate(groups, 1))


def reports_failures(outcome: Outcome, entry: Entry) -> bool:
    """Whether a claim of the entry is a test report with failures, or a failure the record confirms."""
    admitted = {a.admission.text for a in outcome.admitted}
    return any((_quoted_counts(j.claim.text) or {}).get("failed") or j.claim.text in admitted for j in entry.claims)


def completed_parts(outcome: Outcome) -> tuple[list[str], list[str], list[str]]:
    """(passed, failed, tail): every claim the session record or a re-run backs, quoted plainly with how it was
    confirmed, one line per entry, the test reports with failures apart from the rest; then one plain line per test
    failure the agent reported and the record confirms, and, when nothing was re-run, re-running only as an option."""
    passed, failed = [], []
    for entry in claim_entries(outcome.judgements):
        first = entry.claims[0]
        if first.level not in _HOW:
            continue
        line = f"{claim_text(first.claim.text)} ({_HOW[first.level]})"
        others = list(dict.fromkeys(claim_text(j.claim.text) for j in entry.claims if _words(j) != _words(first)))
        if others:
            line += f". Also said as {_numbers_text(others)}"
        (failed if reports_failures(outcome, entry) else passed).append(line)
    tail = []
    for a in outcome.admitted:
        if not a.confirmed or (quoted := _quoted_counts(a.admission.text)) is None or not quoted.get("failed"):
            continue
        n = quoted["failed"]
        how = "confirmed by running again" if a.confirmed == "now" else \
            "confirmed from the session record; not run again"
        tail.append(f"The agent said {n} test{'s' * (n != 1)} failed ({how}).")
    if tail and not outcome.rerun_asked:
        tail.append("To compare with the code before this change, add `--rerun`.")
    return passed, failed, tail


def _numbers(ns: list[int]) -> str:
    """Row numbers in words: 1, or 1 and 2, or 1, 2 and 3."""
    return ", ".join(map(str, ns[:-1])) + (" and " if len(ns) > 1 else "") + str(ns[-1])


def _named(forms: list[str], ns: list[int]) -> str:
    """One kind of row named by its numbers, in the singular or plural wording."""
    return forms[len(ns) > 1].format(n=_numbers(ns))


def _quoted(forms: list[str], texts: list[str]) -> str:
    """Claim rows named by their own quoted text, since the table has no number column; at most `max_named_claims`,
    then "and N more", so the line does not grow with the claims."""
    named, rest = texts[: _NEXT["max_named_claims"]], len(texts) - _NEXT["max_named_claims"]
    text = _numbers_text(named) + (f" {_NEXT['claims_more'].format(n=rest)}" if rest > 0 else "")
    return forms[len(texts) > 1].format(n=text)


def _numbers_text(texts: list[str]) -> str:
    """Quoted texts in words: "a", or "a" and "b", or "a", "b" and "c" (each already quoted)."""
    return ", ".join(texts[:-1]) + (" and " if len(texts) > 1 else "") + texts[-1]


def plain_item(item: str) -> str:
    """An attention item's first line as paste-ready text: no bold marks, backticks, angle brackets or control
    characters, and one line. The Next note and its tests both use this."""
    first = item.split("\n\n")[0]
    for mark in ("**", "`", "<", ">"):
        first = first.replace(mark, "")
    first = "".join(" " if unicodedata.category(c).startswith("C") else c for c in first)
    return " ".join(first.split())


def tasks_of(decision: Decision) -> tuple[str, ...]:
    """The attention items the agent can be asked to fix: not the notes for the person."""
    return tuple(item for item in decision.attention if item not in decision.notes)


def next_note(outcome: Outcome) -> str | None:
    """The NEXT section: a message the person can paste to the agent, built from the Needs your attention items, or
    None when there is nothing to ask (a Done verdict, or no attention item). Each item is named by its number and
    its first line only, so the message stays short; the items themselves are printed once, in their own section."""
    tasks = tasks_of(outcome.decision)
    if outcome.decision.verdict not in (Verdict.PARTLY, Verdict.NOT_DONE) or not tasks:
        return None
    named = " ".join(f"({n}) {plain_item(item)}" for n, item in enumerate(tasks, 1))
    return "Fix these. Then run the checks again and report the exact result: " + named


def read_first_parts(read_first: ReadFirst) -> tuple[list[tuple[str, str, str]], list[str]]:
    """The listed files as (level, path, reason) in report text, and the sentences after them."""
    rows, more = shown(read_first)
    listed = [(r.level, "`" + inline(untrusted(r.path)) + "`", plain(untrusted(r.reason))) for r in rows]
    tail = [more] if more else []
    if read_first.note:
        note = plain(untrusted(read_first.note))
        tail.append(f"Note: {note}.")
    return listed, tail


def _not_read(items) -> list[str]:
    """One "Not read" line per distinct text, in the order first seen, with "(n times)" after one that came n times, so a
    line a script repeats is not printed again and again."""
    counts = Counter(items)
    return [f"Not read: {plain(untrusted(u))}." + (f" ({counts[u]} times)" if counts[u] > 1 else "")
            for u in dict.fromkeys(items)]


def ledger_parts(ledger: Ledger) -> tuple[list[tuple[str, str, str]], list[str]]:
    """The ledger's rows as (level, the claim's sentence, its evidence or reason) in report text, and the sentences after.

    A claim no fact backs is Can't tell with its reason; nothing here is Not backed, and nothing changes the verdict.
    """
    rows = []
    for r in ledger.rows:
        said = "repeated from an agent's report" if r.claim.relayed else r.claim.source
        why = r.evidence or r.reason
        rows.append((r.level.value, plain(untrusted(r.claim.text)), f"{plain(untrusted(why))} ({said})"))
    if ledger.failed:
        return [], [("The list of actions could not be built, so no action was checked. The verdict stays the "
                     "same.")]
    matched, failed, unsure = ledger.counts()
    tail = [f"Actions: {matched} matched, {failed} failed, {unsure} can't tell. They do not change the verdict.",
            "A claim missing from the record is Can't tell, not false. A script or person may have done it."]
    if ledger.script_runs:
        tail.append(f"{ledger.script_runs} shell line{'s' * (ledger.script_runs != 1)} ran a script. The check did not read what it did.")
    tail += _not_read(ledger.unread)
    return rows, tail


def _one_per_sentence(rows: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Rows that differ only in the kind of ban, such as one sentence that bans merging and rebasing, as one row."""
    merged: dict[tuple[str, str, str], list[str]] = {}
    for status, said, seen in rows:
        head, mark, rest = seen.rpartition("; from ")
        before, dot, label = head.rpartition(". ")
        if not mark:
            merged.setdefault((status, said, seen), [])
            continue
        merged.setdefault((status, said, f"{before}{dot}\0{mark}{rest}"), []).append(label)
    return [(status, said, shown.replace("\0", ", ".join(dict.fromkeys(labels))))
            for (status, said, shown), labels in merged.items()]


def prohibition_parts(found: Prohibitions, limit: int = 60) -> tuple[list[tuple[str, str, str]], list[str]]:
    """The prohibitions as (status, the sentence, what the record shows) in report text, and the sentences after.

    Every word that came from a prompt, an instruction file or a command goes through `untrusted` and `plain`. The rows
    are a list: none of them changes the verdict.
    """
    if found.failed:
        return [], ["Your rules could not be read, so none was checked. The verdict stays the same."]
    broken: dict[str, list] = {}
    for b in found.breaks:
        broken.setdefault(b.prohibition, []).append(b)
    unsure = dict(found.unsure)
    left = dict(found.more)
    rows = []
    # a broken one first, then one that can't be told, so a cut list never hides a break
    order = sorted(found.items, key=lambda p: (p.id not in broken, p.id not in unsure))
    for p in order[:limit]:
        said = plain(untrusted(p.sentence))
        where = f"{plain(untrusted(p.label))}; from {plain(untrusted(p.source))}, line {p.line}"
        if p.id in broken:
            hits = broken[p.id]
            shown = "; ".join(f"{plain(untrusted(b.what))} (line {b.line})" for b in hits[:3])
            extra = len(hits) - 3 + left.get(p.id, 0)
            more = f" and {extra} more" if extra > 0 else ""
            rows.append(("Broken", said, f"{shown}{more}. {where}"))
        elif p.id in unsure:
            rows.append(("Can't tell", said, f"{plain(untrusted(unsure[p.id]))}. {where}"))
        elif p.lifted is not None:
            rows.append(("Lifted", said, f"no action broke it while it applied. {where}"))
        else:
            rows.append(("No break seen", said, f"the record shows no action that broke it. {where}"))
        for note, when in (("a later message lifted it", p.lifted), ("a later message may have lifted it", p.doubted)):
            if when is not None:
                text = plain(untrusted(when[2]))
                rows[-1] = (rows[-1][0], rows[-1][1],
                            f"{rows[-1][2]}. {note.capitalize()}, so later actions do not count: {text} (line {when[1]})")
        if p.back is not None:
            text = plain(untrusted(p.back[2]))
            note = f"You may have taken this back: {said} Later: {text} (line {p.back[1]})"
            rows[-1] = (rows[-1][0], rows[-1][1], f"{rows[-1][2]}. {note}")
        if p.reading:
            rows[-1] = (rows[-1][0], rows[-1][1], f"{rows[-1][2]}. {plain(untrusted(p.reading))}")
    more = len(found.items) - len(rows)
    rows = _one_per_sentence(rows)
    count = len(found.breaks)
    broke = len({b.prohibition for b in found.breaks})
    tail = [(f"Your rules: {len(found.items)} found, {broke} broken ({count} action{'s' * (count != 1)}), {len(found.unsure)} can't tell.")]
    tail.append("A broken rule that you typed gives Not done, when nothing you said speaks against it. A rule "
                "that is quoted, pasted, long or from a file does not change the verdict.")
    tail.append("Rules come only from your messages, the starting prompt and loaded instruction files. Nothing "
                "the agent read counts.")
    if more > 0:
        tail.append(f"{more} more rules are not listed here; none of them was broken.")
    if found.unrecognised:
        many = found.unrecognised != 1
        tail.append(f"{found.unrecognised} sentence{'s' * many} that may be a rule {'were' if many else 'was'} not understood or checked.")
    tail.append("The check does not see actions by a script, another session or a person"
                + (f"; {found.script_runs} shell line{'s' * (found.script_runs != 1)} ran a script." if found.script_runs
                   else "."))
    tail += _not_read(found.unread)
    return rows, tail


def safety_parts(found: Safety) -> tuple[list[tuple[str, str, str]], list[str]]:
    """The Touches safety rows as (mentioned or not, the act's sentence, where) in report text, and what follows."""
    words = _SAFETY["text"]
    if found.failed:
        return [], [words["failed"]]
    groups: dict[bool, list] = {False: [], True: []}
    for line in found.lines:
        at = inline(untrusted(line.at))
        at = f"{line.more + 1} times, first at {at}" if line.more else at
        where = f"`{inline(untrusted(line.what))}` ({at}{'; the call failed' if line.failed else ''})"
        tag = "mentioned" if line.mentioned else "not mentioned"
        groups[line.mentioned].append((tag, plain(untrusted(line.title)), where))
    claims = [("said, not shown", plain(untrusted(claim)), words["claim_why"]) for claim in found.claims]
    rows = [*groups[False], *claims, *groups[True]]
    tail = [f"{words['more'].replace('__N__', str(n))[:-1]}: {_SAFETY['ids'][key]}." for key, n in found.cut]
    if not rows:
        return [], [words["none"], *found.notes]
    return rows, [*tail, words["tail"], words["not_looked"], *found.notes]


def safety_line(found: Safety | None) -> str | None:
    """The one line the CLI prints when something touched safety, else None."""
    if found is None or found.failed or not (found.lines or found.claims):
        return None
    unsaid = sum(not x.mentioned for x in found.lines)
    count = len(found.lines) + sum(n for _, n in found.cut)
    parts = [f"Touches safety: {count} line{'s' * (count != 1)}, {unsaid} not mentioned in the last message"]
    if found.claims:
        parts.append(f"{len(found.claims)} said, not shown")
    return "; ".join(parts) + ". See the report; the verdict stays the same."


def activity_line(ledger: Ledger | None, prohibitions: Prohibitions | None) -> str | None:
    """The one line the CLI prints about the actions and prohibitions. Text only: it has no effect on a verdict. None
    when the ledger has no row, so a check with no action claim prints nothing extra."""
    recognised = len(prohibitions.items) if prohibitions is not None else 0
    broken = len({b.prohibition for b in prohibitions.breaks}) if prohibitions is not None else 0
    unrecognised = prohibitions.unrecognised if prohibitions is not None else 0
    if ledger is None or not ledger.rows:
        if not unrecognised:
            return None  # a sentence no rule read is shown even when the session claimed no action
        return (f"Actions: 0 matched, 0 failed, 0 can't tell; Your rules: {recognised} found, {broken} broken, {unrecognised} not "
                "understood")
    matched, failed, unsure = ledger.counts()
    return (f"Actions: {matched} matched, {failed} failed, {unsure} can't tell; Your rules: {recognised} found, {broken} broken, {unrecognised} not "
            "understood")


def _result(r: RerunResult) -> str:
    """A re-run's Result cell."""
    if r.outcome == "could_not_run":
        return f"could not run: {plain(redact(r.reason))}"
    if r.signal is not None:
        return f"killed by signal {r.signal}"
    shown = f"exit {r.exit_code}" if r.exit_code is not None else "no exit code"
    counts = [f"{r.failed} failed"] if r.failed else []
    counts += [f"{r.passed} passed"] if r.passed is not None else []
    return ", ".join([shown, *counts]) + (f" ({plain(redact(r.reason))})" if r.reason and r.outcome == "pass" else "")


def _who(agent: str) -> str:
    """A reporting agent's shortened id."""
    if agent.startswith("child:"):
        return f"linked session {plain(short_id('child', redact(agent.removeprefix('child:'))))}"
    return plain(short_id("agent", redact(agent)))


def _run(f: RunFacts) -> str:
    """Where the check ran. "independently" is kept only for a typed --base commit; beside a base labelled "not
    independent" (recorded by the hook, a ref) it would contradict the label, so it says "outside the session"."""
    if f.mode == "independently" and not (f.base_chosen == "--base" and f.base_commit is not None):
        return "outside the session"
    return _value(f.mode)


def _footer(outcome: Outcome) -> str:
    """The earlier-claims count, the facts of the run, the schema and the record path."""
    f = outcome.facts
    n = outcome.earlier_claims
    earlier = f"Earlier claims: {n}, not checked. The record file lists them.\n" if n else ""
    branch = f"project branch {_value(f.branch)}" if f.branch is not None else "project not on a branch"
    head = f"head {plain(short_id('commit', redact(f.head)))}" if f.head is not None else "head none"
    tree = f"tree {plain(short_id('commit', redact(f.tree)))}" if f.tree is not None else "tree none"
    commit = plain(short_id("commit", redact(f.base_commit))) if f.base_commit is not None else "none"
    base = f"base {_value(f.base_ref)} @ {commit}" if f.base_ref is not None and f.base_commit is not None else \
        f"base {commit}"
    base += _chosen(f.base_chosen, f.base_commit is None and f.base_ref is not None, f.base_ref, f.base_recorded_at,
                    f.base_late)
    facts = " | ".join((f"Session {plain(short_id('session', redact(f.session_id)))}", branch, head, tree, base,
                        f"run {_run(f)}"))
    run = ("\nRunning tests again runs your project's own code on this computer. Clean-up afterwards may be "
           "incomplete.") if outcome.reruns else ""
    run += f"\n{outcome.commands}" if outcome.reruns and outcome.commands else ""
    if outcome.reruns:
        on = f"branch {_value(f.branch)}" if f.branch is not None else "no branch"
        at = plain(short_id("commit", redact(f.head))) if f.head is not None else "none"
        run += f"\nThe new run was on a copy of {on} at commit {at}, plus any files not yet committed."
    if not outcome.rerun_asked:
        run += "\nTests did not run again. Add `--rerun` to run them on a copy of your project."
    source = f"\nSession record read from the file {_value(f.read_from)}." if f.read_from is not None else ""
    head_lines = f"{earlier}{run.lstrip(chr(10))}\n" if run else earlier
    return f"{head_lines}{facts}{source}\nReport format {SCHEMA} | record: {_value(f.record_path_display)}{f.record_note}\n{MADE_BY}"


def _chosen(how: str, refused: bool = False, ref: str | None = None, at: str | None = None,
            late: str | None = None) -> str:
    """How the base was chosen, in the footer's fixed wordings; a --base that gave no commit says so."""
    if how == "recorded":
        when = f" at {_value(at)}" if at else ""
        after = f", late: saved after {_value(late)}, so earlier work is not covered" if late else ""
        return f" (saved by the plugin{when}{after}, not independent)"
    if how == "cloned":
        return " (the session's own clone or new project, not independent)"
    if how == "recovered":
        return " (worked out from git history, not independent)"
    if how == "--base":
        return " (from `--base`, not used)" if refused else " (from `--base`)"
    if how == "--base-ref":
        return f" (from `--base` {_value(ref or '')}, which the agent could change, not independent)"
    if how == "origin/HEAD":
        return " (from `origin/HEAD`, not independent)"
    return f" (from {_value(how)})"


def _value(text: str) -> str:
    """One untrusted fact for the footer's prose: scrubbed, redacted, then made plain."""
    return plain(redact(scrub(text)[0]))
