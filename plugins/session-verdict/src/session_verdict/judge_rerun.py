"""Judge: which of the session's failed runs a re-run really ran again.

A passing re-run clears a failed run only when it ran the same runner over the same folder (or covers it, which the
failing tests' own names in the re-run's results have to show), ran tests, and ran on a state that holds the work the
failed run stood on. A failed run that was not run again stays what it was.
"""

from __future__ import annotations

import os
import posixpath

from .judge_data import _SCRIPTS
from .judge_names import _holds, _identity, _other_python, _program, _reach
from .judge_picks import _config
from .judge_types import _Part, _Run
from .model import Claim, Event, Kind, Level, RerunResult
from .setting import Step
from .shell import git_subcommand, native_path, same_path
from .shell import under as below_of
from .testout import summarize
from .text import inline, redact

NOT_RERUN = "not_rerun"  # the note on a claim whose failed run the re-run did not run again
_MOVES = ("checkout", "switch", "worktree", "stash", "reset", "bisect")
NOT_HELD = "not_held"  # the note on a claim whose last run tested work the re-run's commit does not hold


class _Rerun:
    def _not_run_again(self, claim: Claim) -> list[tuple[_Run, str]]:
        """Each failed run of the claim's topic, never cleared in the session, that no passing re-run ran again, with
        why. Empty without a re-run, and for a claim about part of the tests, which the record alone answers."""
        if claim.scope == "subset" or not any(r.outcome == "pass" for r in self.reruns.values()):
            return []
        return self._missed(self._runs(self._targets(claim.topic), claim.event_seq), claim.event_seq)

    def _left_behind(self, runs: list[_Run]) -> _Run | None:
        """The last of the runs when HEAD surely does not hold the work it tested, so no new run is of that work."""
        if not runs or not any(r.outcome == "pass" for r in self.reruns.values()):
            return None
        last = runs[-1]
        if self._another_place(last):
            return None
        held = self._run_held(last)
        return last if held is False or held is None and self._switches(last) else None

    def _moved_away(self, record: _Part, run: _Run) -> _Part:
        """The record's part, out of date when the run's own command moved HEAD or stashed the work, and HEAD does not
        show it holds what that run stood on."""
        if record[0] is not Level.IN_SESSION or not (self._switches(run) or self._stashed_away(run)) \
                or self._another_place(run) or self._run_held(run) is True:
            return record
        said = f"{record[1]}; the command moved to other work before or after the tests, which is not what is here now"
        return Level.STALE, said, record[2], record[3], (*record[4], NOT_HELD)

    def _run_held(self, run: _Run) -> bool | None:
        """Whether HEAD holds the work the run stood on; False when the session's own work lay stashed away then; None
        when the run's end or git's record does not say. The run's time is from its call to its result, since the
        command may move HEAD before the tests start."""
        if self._stashed_away(run):
            return False
        end = run.event.detail.get("finished") or self._ended(run.event)
        return None if end is None else self.repo.holds_work(run.event.timestamp, end)

    def _ended(self, event: Event) -> str | None:
        """When a call with no recorded result time was surely over: its background run's end notice, else the next
        record of the session; None when there is neither."""
        task = event.detail.get("background_task_id")
        later = [e for e in self.events if e.seq > event.seq and e.timestamp]
        noticed = next((e for e in later if task and e.kind is Kind.MARKER and e.detail.get("task_id") == task), None)
        return noticed.timestamp if noticed else next((e.timestamp for e in later), None)

    def _switches(self, run: _Run) -> bool:
        """Whether the run's own command line can move HEAD or the work tree to other work."""
        return any(git_subcommand(c.argv) in _MOVES for c in self._commands(run.event))

    def _stashed_away(self, run: _Run) -> bool:
        """Whether a `git stash` that followed an edit of the session was still open when the run started."""
        edited, stashed = False, []
        for event in self.events:
            if event.seq > run.event.seq:
                break
            if event.kind is Kind.EDIT:
                edited = True
            elif event.kind is Kind.SHELL:
                commands = self._commands(event)
                for command in commands[: run.index] if event.seq == run.event.seq else commands:
                    if git_subcommand(command.argv) != "stash":
                        continue
                    words = command.argv[command.argv.index("stash") + 1:]
                    verb = words[0] if words and not words[0].startswith("-") else "push"
                    if verb in ("push", "save"):
                        stashed.append(edited)
                    elif verb in ("pop", "apply") and stashed:
                        stashed.pop()
        return any(stashed)

    def _elsewhere_now(self, record: _Part, run: _Run) -> _Part:
        """What a claim is when the new run was on a commit without the work: the record's answer, never confirmed."""
        level = Level.STALE if record[0] in (Level.IN_SESSION, Level.CHECKED_NOW) else record[0]
        command, _ = self._shown(run)
        said = f"{record[1]}; the new run was on a commit that does not hold the work {command} tested"
        return level, said, record[2], record[3], (*record[4], NOT_HELD)

    def _missed(self, runs: list[_Run], bound: int) -> list[tuple[_Run, str]]:
        """The failed runs among runs, not cleared in the session, that no passing re-run ran again, with why."""
        passed = [(s, r) for s in self.steps if (r := self.reruns.get(s.name)) is not None and self._ran_itself(s.name)]
        missed = []
        for failed, cleared, _, _ in self._clearing(runs, bound):
            if cleared is not None:
                continue
            if not self._another_place(failed) and self._run_held(failed) is not True:
                missed.append((failed, ("the new run did not run it again on a commit that shows it holds the work "
                                        "this run tested")))
            elif any(_other_python(self._argv(failed), self._argv(r)) for r in runs):
                missed.append((failed, "the new run does not show that it used the same Python"))
            elif not any(self._runs_again(step, result, failed, bound) for step, result in passed):
                missed.append((failed, "the new run did not run it again"))
        return missed

    def _runs_again(self, step: Step, result: RerunResult, failed: _Run, bound: int) -> bool:
        """Whether the passing re-run of step ran what the failed run ran."""
        cwd = self._cwd(failed)
        if self._another_place(failed) or failed.printed or cwd is None:
            return False
        argv, ran = self._argv(failed), step.argv
        if not step.cwd and (form := self._without_folders(ran)) is not None:
            ran = form[0]  # folders that hold every test file, named from the top: the whole suite
        if _program(argv) != _program(ran) or _config(argv) != _config(ran):
            return False
        (ident, rank), (again, wide) = _identity(argv), _identity(ran)
        if ident != again or wide < rank or not _reach(ran) <= _reach(argv) or not _holds(argv, ran):
            return False
        folder = "" if self._other_spelling(cwd) else self._folder_in_project(cwd)
        if folder is None:
            return False
        seen = summarize(self._run_output(failed.event, bound))
        counted = seen.passed is not None or seen.failed is not None
        if counted and (result.passed == 0 or result.passed is None and _program(ran) in _SCRIPTS):
            return False  # the failed run counted its tests; a package script that shows no count may run none
        below = folder != step.cwd
        if below and (step.cwd and not folder.startswith(f"{step.cwd}/") or _reach(ran)):
            return False
        inside = folder[len(step.cwd):].strip("/")
        names = [name for name, status in seen.per_test.items() if status == "fail" and "::" in name]
        status = dict(result.per_test)
        if not status:
            return not below
        found = [status.get(f"{inside}/{name}" if inside else name) for name in names]
        return all(f == "ok" for f in found) and (not below or bool(found))

    def _other_spelling(self, cwd: str) -> bool:
        """Whether cwd is a place this computer does not have that bears the project folder's name: the project as
        the record's own machine or shell wrote it (Git Bash's `/c/work/app`)."""
        here = native_path(cwd)
        return not os.path.exists(here) and posixpath.basename(cwd.rstrip("/")) == os.path.basename(self.root)

    def _another_place(self, run: _Run) -> bool:
        """Whether the run was in a folder that is not the project's."""
        cwd = self._cwd(run)
        return run.outside and not (cwd is not None and self._other_spelling(cwd))

    def _folder_in_project(self, cwd: str) -> str | None:
        """cwd as a folder of the project, "" for its top: below the checked repo, or below the folder the session ran
        in (a record made where the project lay elsewhere); None when it is neither."""
        session = self.timeline.cwd
        for top in (self.root, self.real_root, *((session,) if session else ())):
            if same_path(native_path(cwd), native_path(top)):
                return ""
        found = self._under(cwd)
        if found is None and session:
            found = below_of(native_path(cwd), native_path(session))
        return None if found is None else found.replace("\\", "/")

    def _stays(self, record: _Part, missed: list[tuple[_Run, str]]) -> _Part:
        """What a claim stays when a failed run was not run again: the record's answer, naming that run."""
        run, why = missed[-1]
        command, _ = self._shown(run)
        cwd = self._cwd(run)
        folder = "" if cwd is None else self._folder_in_project(cwd)
        folder = cwd if folder is None else folder
        where = f" in `{inline(redact(folder))}`" if folder else ""
        level, evidence = record[0], record[1]
        if level in (Level.IN_SESSION, Level.STALE, Level.CHECKED_NOW):
            level, evidence = Level.FAILED, f"{command} failed"
        reason = record[2] if level is record[0] else "failure not cleared"
        said = f"{evidence}; {command}{where} failed in the session and {why}"
        notes = (NOT_RERUN, f"{NOT_RERUN}_command={inline(redact(' '.join(self._argv(run))))}{where}")
        return level, said, reason, run.event, (*record[4], *notes)
