"""Judge: the judging pass and its entry points."""

from __future__ import annotations

import dataclasses
import os
import re

from .added_tests import EVIDENCE as NO_TEST
from .added_tests import TOPIC as NEW_TEST
from .asked_red import asks_red, test_file, test_function
from .claims import Admission, Claims, admissions, left_out, not_english
from .judge_after import _After
from .judge_between import _Between
from .judge_change import _Change
from .judge_clear import _Clear
from .judge_counts import _Counts
from .judge_data import _NOT_RETRIED, _RETRIED, _SKIPPED
from .judge_exec import _Exec
from .judge_folders import _Folders
from .judge_holds import _Holds
from .judge_names_answer import _Answered
from .judge_parts import _Parts
from .judge_place import _Place
from .judge_python import _Python
from .judge_rerun import STASHED_SAID, _Rerun
from .judge_said import _SaidIn
from .judge_scope import _covers_admission
from .judge_target import _Claimed
from .judge_text import PRE_EXISTING, _quoted_counts, _run_matches, _said_by
from .judge_types import Admitted, Judged, RepoView, _Target
from .model import Actor, Gap, Judgement, Kind, Level, RerunResult, Timeline
from .setting import Setting
from .shell import TOPICS, SimpleCommand
from .testout import summarize
from .text import inline, plain, redact, unmark


def _normalize(text: str) -> str:
    """A claim or admission text as a comparison key: emphasis off, blanks collapsed, the closing stop dropped."""
    return " ".join(unmark(text).split()).rstrip(" .")


# "all tests", "the whole suite": a claim that names no part ("all unit tests" names one) and so covers a suite left out
_EVERY_TEST = re.compile(r"\beverything\b|\b(?:all|every|whole|full|entire)\s+(?:of\s+)?(?:the\s+|my\s+|our\s+)?"
                         r"(?:tests?|test\s+suite|suites?|checks?)\b", re.IGNORECASE)


class _Judge(_Between, _Exec, _Place, _Clear, _After, _Claimed, _Rerun, _Change, _Holds, _Answered, _Folders, _Counts,
             _Parts, _SaidIn, _Python):
    """State for one judging pass: the events, the parsed commands and the answers git gave."""

    def __init__(self, timeline: Timeline, setting: Setting | None, reruns: tuple[RerunResult, ...], repo: RepoView):
        """Index the events and the re-runs."""
        self.timeline = timeline
        self.events = sorted(timeline.events, key=lambda e: e.seq)
        self.by_seq = {e.seq: e for e in self.events}
        self.steps = setting.commands if setting is not None else ()
        self.reruns = {r.name: r for r in reruns}
        self.repo = repo
        self.root = os.path.normpath(repo.root)
        self.real_root = os.path.realpath(self.root)
        self.parsed: dict[int, list[SimpleCommand]] = {}
        self.defined: dict[int, tuple[str, ...]] = {}
        self.ignored: dict[str, bool] = {}
        self.trees: dict[str, str | None] = {}
        self.written: frozenset[str] | None = None
        self.places: dict[str, bool] = {}  # per folder a test run was aimed at: whether it is not the project's
        self.ignores: bool | None = None  # whether the session wrote a file saying what git ignores
        self.answered: set[tuple[int, int]] = set()  # red and green runs where the named tests answered the red one
        self.could_not_run: dict[str, tuple[str, list[str]]] = {}
        self.run_gaps: dict[tuple[str, int], tuple[str, list[str]]] = {}

    def run(self, claims: Claims) -> Judged:
        """Judgements in claim order, then mismatches, the re-run gaps and the last check's time."""
        judgements, relayed = [], set()
        unchecked = []
        for claim in claims.final:
            if claim.topic == NEW_TEST:
                judgements.append(Judgement(claim, Level.NOT_BACKED, NO_TEST, _said_by(None), None, "no new test", ()))
                continue
            if claim.topic == "ci":
                if (found := self._ci(claim)) is None:
                    unchecked.append(claim)  # noted in the attention list, never judged
                else:
                    judgements.append(found)
                continue
            judgement, agent = self._claim(claim, claims.reports)
            judgements.append(judgement)
            if agent is not None:
                relayed.add((claim.topic, agent))
        judgements = self._as_run_on(self._as_said(judgements, claims.final_text), claims.final_text)
        gaps = tuple(Gap("rerun_could_not_run", (f"The `{inline(redact(name))}` command could not run again ({plain(redact(reason))}). Those claims rest "
                                                "on the session record."), tuple(ids), None, f"rerun:{name}")
                     for name, (reason, ids) in self.could_not_run.items())
        gaps += tuple(Gap(code, text, tuple(ids), None) for (code, _), (text, ids) in self.run_gaps.items())
        gaps += tuple(Gap("review_claim", (f"The final report says: {plain(redact(c.text))} A review is not a test, and this check did "
                                          "not repeat it."), (), None) for c in claims.notes)
        # a suite the report says it did not run: named on the page, and held against a claim about every test
        whole = tuple(j.claim.id for j in judgements if j.claim.topic in ("test", "all") and _EVERY_TEST.search(j.claim.text))
        gaps += tuple(Gap("suite_left_out", f"The final report says part of the tests did not run: {plain(redact(s))}",
                          whole, None) for s in left_out(claims.final_text))
        gaps += self._held(claims)
        if not claims.final and not_english(claims.final_text):
            gaps += (Gap("report_not_english", ("The final report is not in English, and this check reads only "
                                               "English."), ("every",), None),)
        return Judged(tuple(judgements), self._mismatches(claims.reports, relayed), gaps, self._last_check(),
                      self._as_asked(tuple(self._admitted(a, claims.final_text, judgements)
                                           for a in admissions(claims.final_text)), judgements),
                      ci_unchecked=tuple(unchecked), tested_at=self._tested_at(claims), touched=frozenset(r.name for r in self.reruns.values()
                                                          if r.fails_at_base and self._touched(r)),
                      left_red=self._left_red(), left_behind=self._left_work())

    def _left_red(self) -> str:
        """The last failed test run of the session that no passing re-run ran again, as its command line; else empty."""
        if not self.events or not any(r.outcome == "pass" for r in self.reruns.values()):
            return ""
        bound = self.events[-1].seq + 1
        runs = self._runs(self._targets("test"), bound)
        missed = self._missed(runs, bound)
        return redact(" ".join(self._argv(missed[-1][0]))) if missed else ""

    def _left_work(self) -> str:
        """Why the last test run of the session tested work that is not in what the re-run ran on; else empty."""
        if not self.events:
            return ""
        run = self._left_behind(self._runs(self._targets("test"), self.events[-1].seq + 1))
        if run is None:
            return ""
        return STASHED_SAID if self._stashed_away(run) else "the new run was on a commit that does not hold the work the session tested"

    def _tested_at(self, claims: Claims) -> int:
        """The seq of the last passing whole run of the project's tests; -1 when there is none or a final claim is about
        something else, which such a run does not cover."""
        if not self.events or any(c.topic not in ("test", "all") for c in claims.final):
            return -1
        end = self.events[-1].seq + 1
        return max((r.event.seq for r in self._runs(self._targets("test"), end)
                    if not r.narrowed and not r.outside and self._outcome(r, end)[0] == "pass"), default=-1)

    def _admitted(self, admission: Admission, report: str = "", judgements: list | tuple = ()) -> Admitted:
        """The admission with what answers it: its topic's configured re-runs passing now, and nothing else. A test the
        report says was switched off is answered by nothing: a passing re-run no longer runs it."""
        if admission.off:
            return Admitted(admission, (), "")  # a test switched off is never "old"
        steps = [t.step.name for t in self._targets(admission.topic) if t.step is not None
                 and _covers_admission(t.step, admission)] \
            if admission.topic is not None else []
        passing = bool(steps) and all(self._ran_itself(n) for n in steps) and not self._left_red()
        retried = "" if passing else self._retried(admission, report)
        said_old = bool(PRE_EXISTING.search(f"{admission.text} {self._following(admission, report)}"))
        confirmed = self._confirmed(admission, judgements)
        touched = bool(confirmed) and self._record_touched()
        return Admitted(admission, tuple(steps) if passing else (), retried,
                        "" if passing or retried else self._old_failure(admission, report), said_old,
                        confirmed, touched)

    def _as_asked(self, admitted: tuple[Admitted, ...], judgements: list) -> tuple[Admitted, ...]:
        """The admissions with those marked that are only about tests the person asked to be left failing: a typed
        message asks for a failure, one admission quotes the counts its own run shows, and every test that run shows
        failing is one the starting commit does not define. Another admission counts only when it names those tests."""
        typed = (e.detail.get("text") or "" for e in self.events
                 if e.actor is Actor.MAIN and e.kind is Kind.HUMAN and e.detail.get("typed") is True)
        if not any(asks_red(text) for text in typed):
            return admitted
        for found in admitted:
            if found.confirmed != "record" or (failing := self._new_failures(found, judgements)) is None:
                continue

            def about(a: Admitted, found=found, failing=failing) -> bool:
                named = set(re.findall(r"\btest_\w+", a.admission.text))
                return a is found or a.admission.topic == "test" and bool(named) and named <= failing

            return tuple(dataclasses.replace(a, asked=len(failing)) if about(a) else a for a in admitted)
        return admitted

    def _new_failures(self, found: Admitted, judgements: list) -> set[str] | None:
        """The failing tests of the run behind a confirmed admission, when every one is new; else None."""
        norm = _normalize(found.admission.text)
        claim = next((j for j in judgements if j.claim.topic == "test" and j.evidence_seq is not None
                      and (n := _normalize(j.claim.text)) and n in norm), None)
        if claim is None:
            return None
        summary = summarize(self._run_output(self.by_seq[claim.evidence_seq], claim.claim.event_seq))
        failing = [name for name, status in summary.per_test.items() if status == "fail"]
        if not failing or len(failing) != (summary.failed or 0) + (summary.errors or 0):
            return None
        names = {test_function(name) for name in failing}
        if len(names) != len(failing) or any(self.repo.defined_before(n) is not False for n in names):
            return None
        return names

    def _confirmed(self, admission: Admission, judgements: list | tuple) -> str:
        """"record" or "now" when the admission is about tests and the claim its own sentence made is backed by a
        session run or a re-run whose numbers are the ones the report quoted; else ""."""
        if admission.topic != "test":
            return ""
        norm = _normalize(admission.text)
        claims = [j for j in judgements if j.claim.topic == "test"]
        found = next((j for j in claims if _normalize(j.claim.text) == norm),
                     next((j for j in claims if (n := _normalize(j.claim.text)) and n in norm), None))
        if found is None or (quoted := _quoted_counts(admission.text)) is None or not quoted.get("failed"):
            return ""
        if found.level is Level.IN_SESSION and found.evidence_seq is not None:
            run = self.by_seq.get(found.evidence_seq)
            if run is not None and _run_matches(self._run_output(run, found.claim.event_seq), quoted):
                return "record"
        if found.level is Level.CHECKED_NOW and any(
                (r.passed or 0) == quoted.get("passed", 0) and (r.failed or 0) == quoted["failed"]
                for r in self.reruns.values() if r.outcome == "pass"):
            return "now"
        return ""

    def _record_touched(self) -> bool:
        """A test run's output in the record (a session run's or a re-run's) names a failing test in a file the
        session changed, so the admitted failure could be the session's own."""
        bound = self.events[-1].seq + 1 if self.events else 0
        files = {test_file(name) for r in self._runs(self._targets("test"), bound)
                 for name, status in summarize(self._run_output(r.event, bound)).per_test.items()
                 if status == "fail"}
        files |= {test_file(name) for r in self.reruns.values()
                  for name, status in r.per_test if status == "fail"}
        return bool(files & self._written())

    @staticmethod
    def _following(admission: Admission, report: str) -> str:
        """The sentence of the report right after the admission's, or empty."""
        flat = " ".join(report.split())
        at = flat.find(admission.text)
        return re.split(r"(?<=[.!?])\s+", flat[at + len(admission.text):].strip(), maxsplit=1)[0] if at >= 0 else ""

    def _old_failure(self, admission: Admission, report: str = "") -> str:
        """The command whose failure the report says was there before the work (in the admission's sentence or the one
        after it), when its failing tests also fail at the base commit; else empty. The words alone are never enough:
        the re-run at the base must show it."""
        if not PRE_EXISTING.search(f"{admission.text} {self._following(admission, report)}"):
            return ""
        names = [t.step.name for t in self._targets(admission.topic) if t.step is not None] \
            if admission.topic is not None else list(self.reruns)
        return next((n for n in names if (r := self.reruns.get(n)) is not None and r.outcome == "failed"
                     and r.fails_at_base and not self._touched(r)), "")

    def _retried(self, admission: Admission, report: str) -> str:
        """The command a flaky failure the report names failed and then passed again, unchanged; else empty."""
        text = f"{admission.text} {self._following(admission, report)}"
        if not _RETRIED.search(text) or _NOT_RETRIED.search(text) or _SKIPPED.search(text):
            return ""
        targets = tuple(_Target(None, t) for t in ((admission.topic,) if admission.topic in TOPICS else TOPICS))
        bound = self.events[-1].seq + 1 if self.events else 0
        runs = self._runs(targets, bound)
        cleared = [(f, c) for f, c, _, _ in self._clearing(runs, bound) if f.event.actor is Actor.MAIN]
        if not cleared or any(c is None or f.narrowed or c.narrowed or self._first_problem(f, c, False) is not None
                              for f, c in cleared):
            return ""
        return self._shown(cleared[-1][0])[0]
