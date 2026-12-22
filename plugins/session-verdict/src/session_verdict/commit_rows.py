"""Commit claims against git: the commits made since the session's start settle what the record alone cannot."""
from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable

from .actions import ActionRow, Ledger
from .model import Event, Level

# the short hash git prints for a new commit: `[main 1a2b3c4] message`
_PRINTED = re.compile(r"^\[[^\]\n]*?([0-9a-f]{7,40})\]", re.MULTILINE)


def confirm(ledger: Ledger, events: list[Event], made: tuple[str, ...], exists: Callable[[str], bool]
            ) -> tuple[Ledger, bool]:
    """The ledger with each commit claim judged on git, and whether the final report names a commit git does not hold.

    `made` is the full hashes of the commits since the start. A commit call whose own output prints one of them is
    confirmed though its exit status is not on the record; a claim that names a hash is judged on that hash alone.
    """
    calls = {e.seq: e for e in events}
    missing = False
    rows = []
    for row in ledger.rows:
        claim = row.claim
        if claim.kind == "commit" and not claim.agent_id.startswith("child:"):
            facts = [f for f in ledger.facts
                     if f.kind == "commit" and f.seq < claim.event_seq and f.agent_id == claim.agent_id
                     and f.ok is not False and not f.args["dry"]]
            named = claim.args.get("sha")
            if named:
                held = next((c for c in made if c.startswith(named)), None)
                if held and facts:
                    row = ActionRow(claim, Level.IN_SESSION,
                                    f"`git commit` at line {facts[-1].line}; git holds commit `{held[:7]}`", "")
                elif not held:
                    gone = not exists(named)
                    missing = missing or gone and claim.source == "final report"
                    row = ActionRow(claim, Level.CANT_TELL, "",
                                    f"git holds no commit `{named[:12]}` made since the session began")
            elif row.level is Level.CANT_TELL:
                for fact in reversed(facts):
                    printed = _PRINTED.findall(str(calls[fact.seq].detail.get("output") or ""))
                    held = next((c for p in printed for c in made if c.startswith(p)), None)
                    if held:
                        row = ActionRow(claim, Level.IN_SESSION,
                                        f"`git commit` at line {fact.line}; git holds commit `{held[:7]}`", "")
                        break
        rows.append(row)
    return dataclasses.replace(ledger, rows=tuple(rows)), missing
