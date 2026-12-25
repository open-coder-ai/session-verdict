"""Judge: what happened after a run."""

from __future__ import annotations

import os

from .judge_data import _INSTALLS, _NEVER_RAN, _NON_RUNNERS, _SCRIPT_LAUNCHERS
from .judge_errexit import _plain
from .judge_names import _names_runner, _names_test, _narrowed, _program
from .judge_text import _counts, _form
from .judge_types import _Part, _Run, _Target
from .model import Claim, Event, Kind, Level
from .readonly import unlisted
from .shell import TOPICS, SimpleCommand, launched, runner_topic
from .testout import summarize
from .text import inline, plain, redact, short_id


class _After:
    def _failed_after(self, run: _Run, bound: int) -> tuple[str, int] | None:
        """The first later no-recognised-run command that exited non-zero and names a test run or printed a failure."""
        for event in self.events:
            code = event.detail.get("exit_code")
            if event.seq >= bound:
                break
            if event.kind is not Kind.SHELL or not isinstance(code, int) or code == 0 or code in _NEVER_RAN:
                continue
            seen = summarize(event.detail.get("output") or "")
            marked = bool(seen.failed or seen.errors or seen.bad or seen.collection_error)
            commands = self._commands(event)
            raw = (event.detail.get("command") or "").split() if len(commands) == 1 else []
            for index, command in enumerate(commands):
                argv = _plain(command.argv, self.steps)
                if (event.seq, index) <= (run.event.seq, run.index) or not argv or runner_topic(argv) is not None:
                    continue
                script = bool(raw) and os.path.basename(raw[0]) in _SCRIPT_LAUNCHERS
                if not script and (os.path.basename(argv[0]) in _NON_RUNNERS or unlisted(argv) is None) \
                        or any(argv[:len(i)] == i or _form(argv)[:len(i)] == i for i in _INSTALLS):
                    continue
                if marked or _names_test(argv):
                    return f"`{inline(redact(' '.join(raw) if script else ' '.join(command.argv)))}`", code
        return None

    def _form_after(self, run: _Run, bound: int) -> str | None:
        """The first later command that exited 0, is no recognised run and names the failing runner; as `command`."""
        program = _program(self._argv(run))
        for event in self.events:
            if event.seq >= bound:
                break
            if event.kind is not Kind.SHELL or event.detail.get("exit_code") != 0:
                continue
            for index, command in enumerate(self._commands(event)):
                argv = _plain(command.argv, self.steps)
                if (event.seq, index) <= (run.event.seq, run.index) or not argv or runner_topic(argv) is not None:
                    continue
                if os.path.basename(argv[0]) in _NON_RUNNERS or unlisted(argv) is None \
                        or any(argv[:len(i)] == i or _form(argv)[:len(i)] == i for i in _INSTALLS):
                    continue
                if _names_runner(argv, program):
                    return f"`{inline(redact(' '.join(command.argv)))}`"
        return None

    def _alias_after(self, run: _Run, bound: int) -> str | None:
        """The first command after the run that is named by an alias of the session, as `name` (`alias name=...`)."""
        aliases: dict[str, str] = {}
        for event in self.events:
            if event.seq >= bound:
                break
            if event.kind is not Kind.SHELL:
                continue
            for index, command in enumerate(self._commands(event)):
                argv = command.argv
                if argv[:1] == ("alias",):
                    aliases.update({a.partition("=")[0]: a for a in argv[1:] if "=" in a})
                elif argv and argv[0] in aliases and (event.seq, index) > (run.event.seq, run.index):
                    return f"`{inline(redact(argv[0]))}` (`alias {inline(redact(aliases[argv[0]]))}`)"
        return None

    def _result(self, run: _Run, code: int | None, bound: int) -> str:
        """The run's command and what decided its result: its exit code, else the counts its output shows."""
        command, where = self._shown(run)
        if code is None:
            return f"{command} output shows {self._shows(run, bound)}{where}"
        return f"{command} exit {code}{where}"

    def _shows(self, run: _Run, bound: int) -> str:
        """What the run's own output shows, as counts, or as a passing or failing result where it prints none."""
        said, own = self._said(run, bound), self._own(run, self._run_output(run.event, bound))
        if own is not None and own.outcome and summarize(said).runner is None:
            return "a failing result" if own.outcome == "fail" else "a passing result"
        return _counts(said)

    def _since_change(self, claim: Claim) -> tuple[_Part, _Run] | None:
        """The last failed run after the last change before the claim, else the last unsettled one that did not pass."""
        kinds = tuple(_Target(s, runner_topic(s.argv) or s.name) for s in self.steps)
        kinds += tuple(_Target(None, topic) for topic in TOPICS)
        last = self._last_change(claim.event_seq)
        seen = [r for r in self._runs(kinds, claim.event_seq) if r.event.seq >= last]
        failures: list[_Run] = []
        unknown: dict[str | None, tuple[_Part, _Run]] = {}
        for run in seen:
            outcome, code = self._outcome(run, claim.event_seq)
            argv = _plain(self._commands(run.event)[run.index].argv, self.steps)
            if run.launcher_option and (hidden := launched(argv)) is not None:
                argv = hidden[1]
            topic = next((t.topic for t in kinds if _narrowed(argv, t) is not None), None)
            if outcome == "fail":
                failures.append(run)
            elif outcome != "pass":
                evidence = self._record(claim, run)[1]
                unknown[topic] = (Level.CANT_TELL, evidence, "run after the last change unproven", run.event, ()), run
            elif not run.narrowed:
                unknown.pop(topic, None)  # a later full pass of the same kind settles a run that proved nothing
        failed = None
        # a failure a later pass of the same command clears (the rule the `test` topic uses) is not a failure now
        for run, cleared, why, detail in self._clearing(seen, claim.event_seq):
            if cleared is not None:
                continue
            if why is None:
                outcome, code = self._outcome(run, claim.event_seq)
                failed = (Level.FAILED, self._result(run, code, claim.event_seq), "failed in session", run.event, ()), run
            else:
                failed = self._not_cleared(run, why, detail, seen[-1]), run
        return failed or max(unknown.values(), key=lambda u: u[1].event.seq, default=None)

    def _maybe_run(self, agent: str, bound: int) -> tuple[Event, SimpleCommand] | None:
        """The agent's first command before bound that no table knows, so it may be the run; None when none."""
        for event in self.events:
            if event.seq >= bound:
                break
            if event.kind is not Kind.SHELL or event.agent_id != agent:
                continue
            for command in self._commands(event):
                if command.argv and runner_topic(command.argv) is None \
                        and os.path.basename(command.argv[0]) not in _NON_RUNNERS:
                    return event, command
        return None

    def _no_run(self, relayed: str | None, configured: bool, bound: int) -> _Part:
        """The level of a claim no session run backs."""
        if relayed is not None and relayed.startswith("child:") and not self._readable(relayed):
            child = plain(short_id("child", redact(relayed.removeprefix("child:"))))
            return Level.CANT_TELL, f"depends on linked session {child}, whose record was not read", "child record not read", \
                None, (f"child_id={relayed.removeprefix('child:')}",)
        maybe = self._maybe_run(relayed, bound) if relayed is not None and self._readable(relayed) else None
        if maybe is not None:
            command, where = self._shown(_Run(maybe[0], self._commands(maybe[0]).index(maybe[1]), False))
            return Level.CANT_TELL, f"no known test run; {command}{where} may be it", "unrecognised command", \
                None, (f"agent_id={relayed}",)
        if relayed is not None:
            return Level.NOT_BACKED, "no record that can be read shows a run", "relayed", None, (f"agent_id={relayed}",)
        if configured:
            return Level.CANT_TELL, "the record shows no matching run", "no run", None, ()
        return Level.CANT_TELL, "no command is set up; the record shows no matching run", "no run", None, ()
