"""Judge: the number of tests a claim names against the numbers the runs show."""

from __future__ import annotations

import os

from .judge_names import _program, _reach
from .judge_text import _made_up, _other_count, _short_count, _shown_beside, _shown_passes, _skipped_count
from .judge_types import _Run
from .model import Claim, Level, RerunResult
from .setting import Step
from .testout import tallies

_UNSEEN = "; another passing test run shows no count"


class _Counts:
    def _suite(self, argv: tuple[str, ...], cwd: str | None) -> tuple[tuple[str, ...], str | None]:
        """Whose tests a run runs: its runner, and its folder as one of the project."""
        folder = None if cwd is None else self._folder_in_project(cwd)
        return _program(argv), cwd if folder is None else folder

    def _side_runs(self, claim: Claim, last: tuple[str, ...], cwd: str | None) -> list[_Run]:
        """The other test runs that passed before the claim, newest first and each kind once: not a run of the same
        tests as last, nor a part of a suite that also ran whole."""
        found, seen = [], {(self._suite(last, cwd), _reach(last))}
        for run in reversed(self._runs(self._targets("test"), claim.event_seq)):
            suite, reach = self._suite(self._argv(run), self._cwd(run)), _reach(self._argv(run))
            if (suite, frozenset()) in seen or (suite, reach) in seen or run.outside \
                    or self._outcome(run, claim.event_seq)[0] != "pass":
                continue
            seen.add((suite, reach))
            found.append(run)
        return found

    def _count_gap(self, claim: Claim, run: _Run, output: str) -> tuple[Level, str, str, tuple[str, ...]] | None:
        """(level, words, reason, notes) when the claim's number is not the session's; None when it is, or when either
        side shows none."""
        return self._against(claim, _shown_passes(output), _shown_beside(output), [p for p, _ in tallies(output)],
                             self._argv(run), self._cwd(run),
                             ("count includes skipped", "count contradicted", "count differs"))

    def _new_count_gap(self, claim: Claim, rerun: RerunResult, step: Step,
                       reasons: tuple[str, str, str]) -> tuple[Level, str, str, tuple[str, ...]] | None:
        """The same for a new run, whose own number counts and never the session's older run of the same tests."""
        cwd = os.path.join(self.root, step.cwd) if step.cwd else self.root
        beside = rerun.skipped
        for run in reversed(self._runs(self._targets("test"), claim.event_seq) if rerun.passed is not None else []):
            if self._suite(self._argv(run), self._cwd(run)) == self._suite(step.argv, cwd):
                said = self._said(run, claim.event_seq)
                if _shown_passes(said) == rerun.passed:
                    beside = max(beside or 0, _shown_beside(said) or 0)  # tests expected to fail, which it doesn't count
                break
        parts = [r.passed for r in self.reruns.values() if r.outcome == "pass" and r.passed is not None]
        return self._against(claim, rerun.passed, beside, parts, step.argv, cwd, reasons)

    def _against(self, claim: Claim, shown: int | None, beside: int | None, parts: list[int], argv: tuple[str, ...],
                 cwd: str | None, reasons: tuple[str, str, str]) -> tuple[Level, str, str, tuple[str, ...]] | None:
        """The claim's number against one run's, and against that run's together with the others of the session."""
        skip, short, other = (f(claim, shown, beside) for f in (_skipped_count, _short_count, _other_count))
        if skip is None and short is None and other is None:
            return None
        said = [self._said(r, claim.event_seq) for r in self._side_runs(claim, argv, cwd)]
        if _made_up(claim.count, parts + [p for text in said for p, _ in tallies(text)]):
            return None
        if skip is not None:
            return Level.NOT_BACKED, skip, reasons[0], ()
        if short is not None:
            if any(_shown_passes(text) is None for text in said):
                return Level.CANT_TELL, short + _UNSEEN, reasons[2], ()
            return Level.FAILED, short, reasons[1], (f"count_contradicted={short}",)
        return Level.NOT_BACKED, other, reasons[2], (f"count_differs={other}",)
