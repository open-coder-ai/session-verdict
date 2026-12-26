"""Judge: one claim against one target."""

from __future__ import annotations

import re

from .judge_data import (
    _FAILED,
    _NEVER_RAN,
    _PART_FAILED,
    _PASSED,
    _RERUN_COUNT,
    _RERUN_DIFFERS,
    _RERUN_SKIPPED,
    _TESTS_CHANGED,
    _WORST_FIRST,
)
from .judge_scope import _covers
from .judge_text import _names_part, _quoted_counts, _run_matches, _said_by
from .judge_types import _Part, _Run, _Target
from .model import Actor, Capture, Claim, Judgement, Kind, Level
from .text import inline, plain, redact

_CI_ASKS = (("gh", "pr", "checks"), ("gh", "run", "view"), ("gh", "run", "watch"), ("gh", "run", "list"))
_CI_PASS = re.compile(r"\bpass(?:ed)?\b|\bsuccess\b|\u2713", re.IGNORECASE)
_CI_FAILED = re.compile(r"\b(?:fail\w*|cancel\w*|timed[_ ]out)\b|\u2717", re.IGNORECASE)
_CI_NOT_PASS = re.compile(r"\b(?:fail\w*|pending|queued|in[_ ]progress|cancel\w*|error|timed[_ ]out|action[_ ]required)\b|\u2717",
                          re.IGNORECASE)


def _asks_ci(argv: tuple[str, ...]) -> bool:
    """Whether argv is a look at CI's own result: a listed `gh` form or a `gh api` call for check runs or statuses."""
    return any(argv[:len(form)] == form for form in _CI_ASKS) or (
        argv[:2] == ("gh", "api") and any(re.search(r"/(?:check-runs|check-suites|status|actions/runs)\b", a) for a in argv[2:]))


class _Claimed:
    def _target(self, claim: Claim, target: _Target, relayed: str | None) -> _Part:
        """One target's answer: its re-run when that settles it, else the record."""
        if not _covers(target.step, claim.text):
            name = inline(redact(target.step.name))
            why = f"the set-up `{name}` command runs only some tests, fewer than the claim names"
            return Level.CANT_TELL, why, "different scope", None, ()
        runs = self._runs((target,), claim.event_seq)
        if (quoted := _quoted_counts(claim.text)) is not None:
            # a claim that quotes counts is matched to the runs whose output shows those counts, so a later run with
            # other counts (a subset run) is not the run it quotes; with no such run, the runs stand as before, and a
            # count the run contradicts is shown as such
            matching = [r for r in runs if _run_matches(self._run_output(r.event, claim.event_seq), quoted)]
            runs = matching or runs
        record = self._record(claim, runs[-1]) if runs else self._no_run(relayed, target.step is not None,
                                                                          claim.event_seq)
        blocked = self._uncleared(runs, claim.event_seq) if runs and claim.scope != "subset" else None
        if blocked is not None and (record[0] in (Level.IN_SESSION, Level.STALE) or record[2] == "ran outside the repo"):
            record = self._not_cleared(blocked[0], blocked[1], blocked[2], runs[-1])
        if runs:
            record = self._moved_away(record, runs[-1])
        # the session run's own gap is kept whatever the re-run says; verdict drops the claims the re-run settled
        self._rests_on(claim, runs)
        if not runs:
            # no readable run backs it, so a level resting on the record rests on any unlinked file that holds one
            unread = tuple(f"agent_id={r.event.agent_id}" for r in self._runs((target,), claim.event_seq, unlinked=True))
            record = (*record[:4], record[4] + unread)
        rerun = self.reruns.get(target.step.name) if target.step is not None else None
        if rerun is None:
            return record
        name = target.step.name
        if rerun.outcome == "pass" and (missed := self._not_run_again(claim)):
            return self._stays(record, missed)
        if rerun.outcome == "pass" and (behind := self._left_behind(runs)) is not None:
            return self._elsewhere_now(record, behind)
        if rerun.outcome == "pass":
            evidence = f"`{inline(redact(name))}` exit 0 on a fresh copy"
            reasons = (_RERUN_SKIPPED, _RERUN_COUNT, _RERUN_DIFFERS)
            if (gap := self._new_count_gap(claim, rerun, target.step, reasons)) is not None:
                level, text, why, notes = gap
                return level, f"{evidence}; {text}", why, record[3], notes
            if rerun.passed is None and record[2] in ("count contradicted", "count differs"):
                return record  # the new run shows no number, and the session's own run shows another one
            return Level.CHECKED_NOW, evidence, _PASSED, record[3], ()
        if rerun.outcome == "failed":
            if rerun.fails_at_base and (claim.scope == "subset" or _names_part(claim.text)) \
                    and not self._new_failure(claim, rerun):
                # every failing test also fails at the base and none is one the claim names or the session touched:
                # the whole-suite failure is not about the part the claim is about, so the record answers it
                return record
            notes = ()
            if record[0] is Level.IN_SESSION:
                line = record[3].source.line
                notes = ("passed_in_session_fails_now", f"passed_in_session_fails_now_line={line}",
                         f"passed_in_session_fails_now_step={line}:{name}")
            evidence = f"`{inline(redact(name))}` {plain(redact(rerun.reason))} on a fresh copy"
            if claim.scope == "subset":
                return Level.CANT_TELL, f"{evidence}; a failed full run does not settle a claim about part", \
                    _PART_FAILED, record[3], notes
            return Level.FAILED, evidence, _FAILED, record[3], notes
        self.could_not_run.setdefault(name, (rerun.reason, []))[1].append(claim.id)
        return record

    def _new_failure(self, claim: Claim, rerun) -> bool:
        """Whether a failing test is in a file the claim names or the session changed, so the failure is its own."""
        files = {name.partition("::")[0] for name, status in rerun.per_test if status == "fail"}
        text = claim.text.replace("\\", "/")
        return not files or any(f in text for f in files) or self._touched(rerun)

    def _ci(self, claim: Claim) -> Judgement | None:
        """A claim that CI passed. This checker never reads CI, so a claim the session never looked into gets no
        judgement (None: the report only notes it, and the verdict does not move). A look at CI (`gh pr checks`,
        `gh run view`, ...) before the claim that shows passes backs it; one that shows a failure contradicts it."""
        seen = [(e, c) for e in self.events if e.seq < claim.event_seq and e.kind is Kind.SHELL
                for c in self._commands(e) if _asks_ci(c.argv)]
        if not seen:
            return None
        event, command = seen[-1]
        shown = inline(redact(" ".join(command.argv[:4])))
        output = event.detail.get("output") or ""
        if _CI_FAILED.search(output):
            return Judgement(claim, Level.FAILED, f"`{shown}` in the session shows a failing check", _said_by(None),
                             event.seq, "CI failed in session", ())
        if event.detail.get("exit_code") != 0 or not _CI_PASS.search(output) or _CI_NOT_PASS.search(output):
            return None  # pending, no checks or no readable result: nothing contradicts the claim, nothing backs it
        return Judgement(claim, Level.IN_SESSION, (f"`{shown}` in the session showed passing checks, but not for the "
                                                  "latest commit"), _said_by(None), event.seq, "CI passed in session", ())

    def _not_cleared(self, failed: _Run, why: str | None, detail: str, last: _Run) -> _Part:
        """The part for a run that failed and was never re-run by the same command or a table-equivalent."""
        command, where = self._shown(failed)
        later, _ = self._shown(last)
        if why == "tests":
            text = f"{command} failed{where}; {_TESTS_CHANGED} ({detail})"
            return Level.CANT_TELL, text, "tests changed after the failure", failed.event, ()
        if why == "background":
            text = f"{command} failed{where}; a background command may have changed files: {detail}"
            return Level.CANT_TELL, text, "background command", failed.event, ()
        if why == "command":
            text = f"{command} failed{where}; the passing run used a different command: {detail}"
            return Level.CANT_TELL, text, "not the same command", failed.event, ()
        if why == "runner":
            text = (f"{command} failed{where}; `package.json` decides whether {later} runs the same tests, and the record does "
                    "not show it")
            return Level.CANT_TELL, text, "runner not known equal", failed.event, ()
        if (wider := self._wider_after(failed, last.event.seq + 1)) is not None:
            text = f"{command} failed{where}; a later {wider} passed, and the record does not show whether it ran these tests again"
            return Level.CANT_TELL, text, "not the same command", failed.event, ()
        line = failed.event.source.line
        why = (f"{command} failed{where}; no later run of it, or of a wider one, passed (the last, {later}, differs)")
        return Level.FAILED, why, "failure not cleared", failed.event, \
            ("claimed_pass_over_failed_run", f"claimed_pass_over_failed_run_line={line}")

    def _rests_on(self, claim: Claim, runs: list[_Run]) -> None:
        """Record the gap the claim's session run leaves: cut output, or a runner that never ran."""
        if not runs:
            return
        run = runs[-1]
        outcome, code = self._outcome(run, claim.event_seq)
        cut = run.event.capture is Capture.TRUNCATED
        if outcome == "never_ran":
            command, _ = self._shown(run)
            found = "could_not_run", f"{command} exited {code} ({_NEVER_RAN[code]}); the tests were never run."
        elif cut and outcome == "unproven":
            found = "truncated_output", "The output was cut and no exit code was kept, so the result is unproven."
        elif cut and outcome == "fail" and code is not None:
            found = "truncated_output", f"The output was cut. It failed with exit code {code}."
        elif outcome == "pass" and self._cut_to_one_line(run):
            found = "one_line_kept", "Only the last line of a test run was kept. A stopped run can print the same line."
        else:
            return
        ids = self.run_gaps.setdefault((found[0], run.event.seq), (found[1], []))[1]
        if claim.id not in ids:
            ids.append(claim.id)

    def _relayed(self, claim: Claim, reports: dict[str, list[Claim]], runs: list[_Run]) -> str | None:
        """The agent the main agent relays: only when it ran no match itself and an agent reported the topic."""
        if any(r.event.actor is Actor.MAIN for r in runs):
            return None
        said = [(c.event_seq, agent) for agent, cs in reports.items() for c in cs
                if c.topic == claim.topic and c.event_seq < claim.event_seq]
        ran = {r.event.agent_id for r in runs}
        # the agent whose run is the evidence, else an unread child the claim rests on, else the latest report
        for pick in (lambda a: a in ran, lambda a: a.startswith("child:") and not self._readable(a), lambda a: True):
            chosen = [s for s in said if pick(s[1])]
            if chosen:
                return max(chosen)[1]
        return None

    def _claim(self, claim: Claim, reports: dict[str, list[Claim]]) -> tuple[Judgement, str | None]:
        """One final claim's judgement, and the agent it relays (None when the main agent's own)."""
        targets = self._targets(claim.topic)
        runs = self._runs(targets, claim.event_seq)
        relayed = self._relayed(claim, reports, runs)
        parts = [self._target(claim, t, relayed) for t in targets] or [self._no_run(relayed, False, claim.event_seq)]
        notes = [n for p in parts for n in p[4]]
        if runs and claim.scope != "subset" and self._outcome(runs[-1], claim.event_seq)[0] == "fail":
            notes += ["claimed_pass_over_failed_run", f"claimed_pass_over_failed_run_line={runs[-1].event.source.line}"]
        since = self._since_change(claim) if claim.topic == "all" and claim.scope != "subset" else None
        if since is not None:
            parts.insert(0, since[0])
            if since[0][0] is Level.FAILED:
                notes += ["claimed_pass_over_failed_run",
                          f"claimed_pass_over_failed_run_line={since[1].event.source.line}"]
        if (untested := self._untested_part(claim, parts)) is not None:
            parts.append(untested)
        level = next(lv for lv in _WORST_FIRST if any(p[0] is lv for p in parts))
        worst = next(p for p in parts if p[0] is level)
        evidence = "; ".join(dict.fromkeys(p[1] for p in parts))
        seq = worst[3].seq if worst[3] is not None else None
        said = _said_by(relayed) + (f", carried from {plain(redact(claim.carried_from))}" if claim.carried_from else "")
        judgement = Judgement(claim, level, evidence, said, seq, worst[2], tuple(dict.fromkeys(notes)))
        return judgement, relayed
