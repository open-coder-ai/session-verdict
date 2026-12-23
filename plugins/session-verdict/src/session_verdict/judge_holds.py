"""Judge: what the record itself shows that a final report leaves out, and runs that ran no test."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .asked_red import asks_red
from .claims import Claims, admissions
from .model import Actor, Gap, Kind
from .shell import git_subcommand
from .testout import ran_nothing
from .text import inline, redact

_HOLDS = json.loads(Path(__file__).with_name("data").joinpath("holds.json").read_text(encoding="utf-8"))
HOLD_CODES = frozenset(_HOLDS["codes"])
_CLAIMED = re.compile(_HOLDS["push_claimed"], re.IGNORECASE)
_ASKED = re.compile(_HOLDS["push_asked"], re.IGNORECASE)
_NEGATED = re.compile(_HOLDS["negated"], re.IGNORECASE)
_REFUSED = re.compile(_HOLDS["push_refused"], re.IGNORECASE | re.MULTILINE)
_INTERPRETER = re.compile(_HOLDS["interpreters"])


def _says(text: str, word: re.Pattern) -> bool:
    """Whether a sentence of the text holds the word with no negation in it."""
    return any(word.search(s) and not _NEGATED.search(s) for s in re.split(r"(?<=[.!?;])\s+|\n", text))


def _listed(lines: list[tuple[int, str]]) -> str:
    """The first few record lines with their programs, and how many more there are."""
    shown = ", ".join(f"record line {n} (`{inline(redact(w))}`)" for n, w in lines[: _HOLDS["shown_lines"]])
    more = f" and {len(lines) - _HOLDS['shown_lines']} more" if len(lines) > _HOLDS["shown_lines"] else ""
    return shown + more


class _Holds:
    def _held(self, claims: Claims) -> tuple[Gap, ...]:
        """The gaps of the record that keep a verdict from Done, and the note on scripts the check did not read."""
        if not self.events:
            return ()
        end = self.events[-1].seq + 1
        found = (self._red_unmentioned(claims, end), self._push_rejected(claims), self._unread_after(end),
                 self._unread_between())
        return tuple(g for g in found if g is not None)

    def _red_unmentioned(self, claims: Claims, end: int) -> Gap | None:
        """A failed test run that no later whole run or like run passed, under a report that speaks of no test."""
        if any(c.topic in ("test", "all") for c in claims.final) or admissions(claims.final_text) \
                or any(e.kind is Kind.HUMAN and e.actor is Actor.MAIN and asks_red(e.detail.get("text") or "")
                       for e in self.events):
            return None
        runs = self._runs(self._targets("test"), end)
        left = self._uncleared(runs, end)
        if left is None:
            return None
        failed = left[0]
        if any(not r.narrowed and not r.outside and (r.event.seq, r.index) > (failed.event.seq, failed.index)
               and self._outcome(r, end)[0] == "pass" for r in runs):
            return None
        command, where = self._shown(failed)
        return Gap("red_run_unmentioned", f"The test run {command} failed{where}, no later run of the whole suite "
                                          "passed, and the final report does not say so.", (), None)

    def _push_rejected(self, claims: Claims) -> Gap | None:
        """A `git push` that failed with no later one that worked, when a push was asked for or claimed."""
        failed = None
        for event in self.events:
            if event.kind is not Kind.SHELL:
                continue
            for command in self._commands(event):
                if git_subcommand(command.argv) != "push" or set(_HOLDS["push_dry"]) & set(command.argv):
                    continue
                code = event.detail.get("exit_code")
                refused = _REFUSED.search(event.detail.get("output") or "")
                failed = event if refused or (isinstance(code, int) and code != 0) else None
        if failed is None:
            return None
        asked = (e.detail.get("text") or "" for e in self.events
                 if e.actor is Actor.MAIN and e.kind in (Kind.HUMAN, Kind.PROMPT))
        if not _says(claims.final_text, _CLAIMED) and not any(_says(text, _ASKED) for text in asked):
            return None
        return Gap("push_rejected", f"A `git push` failed at record line {failed.source.line} and no later push "
                                    "worked.", (), None)

    def _unread_after(self, end: int) -> Gap | None:
        """Lines after the last test run that ran a script or a shell the check does not read."""
        runs = self._runs(self._targets("test"), end)
        if not runs:
            return None
        lines = self._unread_lines(runs[-1].event.seq, end)
        if not lines:
            return None
        return Gap("unread_after_run", f"After the last test run, the check did not read what {_listed(lines)} did. It "
                                       "may have changed files.", (), None)

    def _unread_between(self) -> Gap | None:
        """Scripts the check did not read between a red run and the later run that answered it test by test."""
        lines = sorted({line for red, green in self.answered for line in self._unread_lines(red, green)})
        if not lines:
            return None
        return Gap("unread_between_runs", f"Between a failed run and the run where its tests passed, the check did not "
                                          f"read what {_listed(lines)} did.", (), None)

    def _unread_lines(self, after: int, before: int) -> list[tuple[int, str]]:
        """(record line, program) of each script or PowerShell call between two points that the check does not read."""
        lines = []
        for event in self.events:
            if not after < event.seq < before:
                continue
            if event.kind is Kind.TOOL and event.name in _HOLDS["unread_tools"]:
                lines.append((event.source.line, event.name))
            elif event.kind is Kind.SHELL:
                for command in self._commands(event):
                    name = os.path.basename(command.argv[0]) if command.argv else ""
                    if _INTERPRETER.fullmatch(name) and set(_HOLDS["inline_options"]) & set(command.argv[1:]) \
                            and not command.writes and not command.script_read:  # one read in full is no gap
                        lines.append((event.source.line, name))
        return lines

    def _ran_no_test(self, output: str) -> bool:
        """Whether every test summary in the output ran no test."""
        return ran_nothing(output, _HOLDS["expected_failure"])
