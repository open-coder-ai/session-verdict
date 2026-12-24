"""Write the exported record and the run-info file as JSON with sorted keys."""
from __future__ import annotations

import json
from bisect import bisect_right
from pathlib import Path

from . import __version__
from .claims import Claims
from .model import Claim, Event, Gap, Judgement, Mismatch, RerunResult, Timeline
from .report import Outcome
from .text import escape, json_text, redact, scrub

# an exported artifact over this many bytes is cut (record.json) and marked; the limit is in data/limits.json
MAX_ARTIFACT_BYTES = json.loads(Path(__file__).with_name("data").joinpath("limits.json").read_text(encoding="utf-8"))[
    "max_artifact_bytes"]
RECORD_SCHEMA = 1
RUN_INFO_SCHEMA = 1
# the detail an event keeps in the record; outputs, message bodies and file contents stay in the transcript
_DETAIL = ("agent_id", "background", "child_id", "command", "cwd", "exit_code", "path", "subtype", "unread", "via")


def _dump(value) -> str:
    """JSON as both files are written: indented, sorted keys, UTF-8, no raw control character, one newline."""
    return json_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)) + "\n"


def _clean(value):
    """Every string, keys included, scrubbed of invisible characters, escaped to valid UTF-8 and redacted."""
    if isinstance(value, str):
        return redact(escape(scrub(value)[0]))
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _event(e: Event) -> dict:
    """One event without its clock time."""
    return {"seq": e.seq, "kind": e.kind.value, "session_id": e.session_id, "agent_id": e.agent_id,
            "parent_agent_id": e.parent_agent_id, "actor": e.actor.value,
            "source": {"file": e.source.file, "line": e.source.line}, "status": e.status.value,
            "confidence_of_capture": e.capture.value, "tool_use_id": e.tool_use_id, "name": e.name,
            "detail": {k: e.detail[k] for k in _DETAIL if k in e.detail}}


def _claim(c: Claim) -> dict:
    """One claim."""
    row = {"id": c.id, "text": c.text, "topic": c.topic, "scope": c.scope, "count": c.count,
           "event_seq": c.event_seq, "agent_id": c.agent_id, "final": c.final}
    # present only on a claim carried from an earlier report, so every other record is unchanged
    return {**row, "carried_from": c.carried_from} if c.carried_from else row


def _judgement(j: Judgement) -> dict:
    """One final claim's label with its reason."""
    return {"claim_id": j.claim.id, "level": j.level.value, "evidence": j.evidence, "said_by": j.said_by,
            "evidence_seq": j.evidence_seq, "reason": j.reason, "notes": list(j.notes)}


def _rerun(r: RerunResult) -> dict:
    """One re-run's result."""
    return {"name": r.name, "argv": list(r.argv), "outcome": r.outcome, "reason": r.reason,
            "exit_code": r.exit_code, "signal": r.signal, "passed": r.passed, "failed": r.failed,
            "code_checked": r.code_checked}


def _gap(g: Gap) -> dict:
    """One gap with the claims it affects and its subject."""
    return {"code": g.code, "text": g.text, "affects": list(g.affects), "next_step": g.next_step,
            "subject": g.subject}


def _mismatch(m: Mismatch) -> dict:
    """One report that contradicts its own agent's record."""
    return {"agent_id": m.agent_id, "report_text": m.report_text, "own_record": m.own_record, "line": m.line,
            "relayed": m.relayed}


def _record(outcome: Outcome, timeline: Timeline, claims: Claims) -> dict:
    """The record as a dict: every event, every claim, each label and gap, the hashes and the tree; no clock time."""
    return {
        "record_schema": RECORD_SCHEMA,
        "version": __version__,
        "session_id": outcome.facts.session_id,
        "tree": outcome.facts.tree,
        "head": outcome.facts.head,
        "transcript_hashes": dict(timeline.transcript_hashes),
        "events": [_event(e) for e in sorted(timeline.events, key=lambda e: e.seq)],
        "claims": {"final": [_claim(c) for c in claims.final], "earlier": [_claim(c) for c in claims.earlier],
                   "reports": {agent: [_claim(c) for c in cs] for agent, cs in claims.reports.items()}},
        "judgements": [_judgement(j) for j in outcome.judgements],
        "reruns": [_rerun(r) for r in outcome.reruns],
        "commands_from": outcome.commands,
        "gaps": [_gap(g) for g in outcome.decision.gaps],
        "mismatches": [_mismatch(m) for m in outcome.mismatches],
        "verdict": outcome.decision.verdict.value,
        "why": outcome.decision.why,
    }


def record_json(outcome: Outcome, timeline: Timeline, claims: Claims) -> str:
    """The exported record: every event, every claim, each label and gap, the hashes and the tree; no clock time."""
    return _dump(_clean(_record(outcome, timeline, claims)))


def _bytes(text: str) -> int:
    """The size of text as it is written."""
    return len(text.encode("utf-8", "backslashreplace"))


def _dropped(record: dict) -> dict:
    """The sections the second cut empties, each with how many entries it held."""
    claims = record["claims"]
    counts = {"claims": len(claims["final"]) + len(claims["earlier"]) + sum(map(len, claims["reports"].values())),
              "judgements": len(record["judgements"]), "reruns": len(record["reruns"]),
              "mismatches": len(record["mismatches"])}
    return {name: n for name, n in counts.items() if n}


def _prefix(items: list) -> list[int]:
    """The running size of each item as nested in the record, so a cut is a search in the totals."""
    prefix = [0]
    for item in items:
        one = _dump(item)
        prefix.append(prefix[-1] + _bytes(one) + 4 * one.count("\n") + 1)
    return prefix


def _squeeze(fewer: dict, events: list, prefix: list[int], mark: dict, cap: int) -> tuple[str, int, bool]:
    """The record with as many leading events as fit the cap, its size checked by a real dump; and whether it fits."""
    base = {**mark, "sections_cut": ["events", *mark["sections_cut"]]}
    budget, keep, text, size = cap - _bytes(_dump({**fewer, "events": [], "truncated": base})), 0, "", 0
    for _ in range(32):
        keep = max(0, bisect_right(prefix, budget) - 1)
        cut = {**mark, "events_kept": keep, "sections_cut": (["events"] if keep < len(events) else []) + mark["sections_cut"]}
        text = _dump({**fewer, "events": events[:keep], "truncated": cut})
        size = _bytes(text)
        if size <= cap or keep == 0:
            break
        budget -= max(size - cap, 1)
    return text, keep, size <= cap


def _fewer_gaps(trimmed: dict, mark: dict, cap: int) -> tuple[dict, dict]:
    """The trimmed record with the first gaps that fit the cap beside no events, and the mark naming how many went."""
    gaps = trimmed.get("gaps", [])
    prefix = _prefix(gaps)
    named = {**mark, "gaps_total": len(gaps), "gaps_kept": 0, "gaps_dropped": len(gaps), "sections_cut": ["gaps"]}
    budget = cap - _bytes(_dump({**trimmed, "gaps": [], "events": [], "truncated": named}))
    keep = 0
    for _ in range(32):
        keep = max(0, bisect_right(prefix, budget) - 1)
        named = {**named, "gaps_kept": keep, "gaps_dropped": len(gaps) - keep}
        size = _bytes(_dump({**trimmed, "gaps": gaps[:keep], "events": [], "truncated": named}))
        if size <= cap or keep == 0:
            break
        budget -= max(size - cap, 1)
    return {**trimmed, "gaps": gaps[:keep]}, named


def bounded_record(outcome: Outcome, timeline: Timeline, claims: Claims, cap: int) -> tuple[str, int | None, int]:
    """The record within cap bytes: the whole one, else events, then claims, then gaps cut, else the verdict alone."""
    record = _clean(_record(outcome, timeline, claims))
    whole = _dump(record)
    events = record["events"]
    if _bytes(whole) <= cap:
        return whole, None, len(events)
    prefix = _prefix(events)
    trimmed = {**record, "claims": {"final": [], "earlier": [], "reports": {}}, "judgements": [], "reruns": [],
               "mismatches": []}
    base = {"events_kept": len(events), "events_total": len(events), "max_artifact_bytes": cap, "sections_cut": [],
            "sections_dropped": {}}
    tries = ((record, base), (trimmed, {**base, "sections_dropped": _dropped(record)}))
    for fewer, mark in tries:
        text, keep, fits = _squeeze(fewer, events, prefix, mark, cap)
        if fits:
            return text, keep, len(events)
    fewer, mark = _fewer_gaps(*tries[1], cap)
    text, keep, fits = _squeeze(fewer, events, prefix, mark, cap)
    if fits:
        return text, keep, len(events)
    names = ["events", "gaps", "claims", "judgements", "reruns", "mismatches"]
    minimal = {"record_schema": record["record_schema"], "verdict": record["verdict"],
               **{k: record[k] for k in ("version",) if k in record},
               "truncated": {**base, "events_kept": 0, "sections_cut": names, "sections_dropped": _dropped(record),
                             "gaps_total": len(record.get("gaps", [])), "gaps_kept": 0, "gaps_dropped": len(record.get("gaps", []))}}
    return _dump(minimal), 0, len(events)


def run_info_json(durations: dict[str, float], started: str) -> str:
    """The run's clock: when it started and how long each stage took; kept out of the compared files."""
    return _dump({"run_info_schema": RUN_INFO_SCHEMA, "started": started, "durations": dict(durations)})
