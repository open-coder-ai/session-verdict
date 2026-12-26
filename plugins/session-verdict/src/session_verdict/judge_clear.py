"""Judge: whether a later pass clears a failure."""

from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path

from .command_writes import command_writes
from .judge_data import _NARROWING, _NEVER_RAN, PART_OF_FAILED_RUN
from .judge_exec import _ENDS, _run_end
from .judge_names import (
    _ambiguous,
    _folders,
    _hides_errors,
    _holds,
    _identity,
    _named,
    _other_place,
    _other_python,
    _program,
    _reach,
)
from .judge_picks import _config
from .judge_text import _passes
from .judge_types import _Part, _Run
from .model import Actor, Capture, Claim, Kind, Level
from .shell import is_absolute, native_path, runner_words
from .testfiles import has_tests
from .testout import interrupted, silent, summarize
from .text import inline, plain, redact, short_id

_WIDER = _NARROWING["wider"]
_WIDER_READ = 200_000
_OFF = {tool: {name: re.compile(p) for name, p in files.items()}
        for tool, files in _NARROWING["switched_off"].items() if tool != "note"}
_ALIASES = {"mvnw": "mvn", "gradlew": "gradle"}


def _read_head(path: Path) -> str | None:
    """The start of a plain file of the project, up to a size; None for a link, a missing file or one not readable."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open(encoding="utf-8", errors="replace") as handle:
            return handle.read(_WIDER_READ)
    except OSError:
        return None


def _without_comments(text: str) -> str:
    """The XML text with its comments cut, in one pass; an unclosed comment runs to the end."""
    kept, at = [], 0
    while (start := text.find("<!--", at)) >= 0:
        kept.append(text[at:start])
        end = text.find("-->", start + 4)
        if end < 0:
            return "".join(kept)
        at = end + 3
    return "".join([*kept, text[at:]])


def _switched_off(folder: str, program: str) -> str:
    """The file of the folder that switches this build tool's tests off; else empty. An XML comment is not read."""
    name = posixpath.basename(program.replace("\\", "/")).removesuffix(".cmd").removesuffix(".bat")
    for file, rx in _OFF.get(_ALIASES.get(name, name), {}).items():
        text = _read_head(Path(folder, file))
        if text is not None and rx.search(_without_comments(text) if file.endswith(".xml") else text):
            return file
    return ""


def _words(argv: tuple[str, ...]) -> str:
    """The command as words for the table of wider commands: the program by its file name, quiet options dropped."""
    return " ".join([posixpath.basename(argv[0].replace("\\", "/")),
                     *(w for w in argv[1:] if w not in _WIDER["quiet"])]) if argv else ""


def _runs_it(folder: str, wider: str, word: str | None) -> bool:
    """Whether the folder's own file for the wider command is there and names the runner (no word: gradle's `build` and
    `check` run its tests). The file is only read, up to a size; a link is not followed."""
    program = wider.split()[0]
    for name in _WIDER["files"].get(program, ()):
        text = _read_head(Path(folder, name))
        if text is None:
            continue
        if word is None:
            return True
        if program == "make":
            target = re.escape(wider.split()[1])
            text = "\n".join(re.findall(rf"^{target}\s*:.*\n((?:[\t ].*\n?)*)", text, re.MULTILINE))
        if word in text:
            return True
    return False


# SV-J N2: the record shows no write after the run; a write the record cannot show (a script, a tool) is not seen here
_NO_LATER_CHANGE = "no later change recorded"


def _one_spelling(path: str) -> str:
    """A drive path (Windows) in one form, so a write is seen whatever its slashes and case; any other path as it is."""
    native = native_path(path).replace("\\", "/")
    return native.casefold() if native[1:2] == ":" else path


class _Clear:
    def _clearing(self, runs: list[_Run], bound: int) -> list[tuple[_Run, _Run | None, str | None, str]]:
        """Each failed run with the first later pass of the same command, and why none (tests, background, command, runner)."""
        passes = []
        for k, run in enumerate(runs):
            if self._outcome(run, bound)[0] == "pass" and not self._ran_no_test(self._said_or_all(run, bound)):
                argv = self._argv(run)
                passes.append((k, run, *_identity(argv), _reach(argv), run.narrowed, _config(argv), self._cwd(run)))
        found = []
        for k, run in enumerate(runs):
            if self._outcome(run, bound)[0] != "fail":
                continue
            if run.printed:
                found.append((run, self._cleared_printed(run, passes, bound), None, ""))
                continue
            argv = self._argv(run)
            key, rank = _identity(argv)
            reach, config, cwd = _reach(argv), _config(argv), self._cwd(run)
            later = [p for p in passes if p[0] > k]
            same = [p[1] for p in later if p[2] == key and p[3] >= rank and p[4] <= reach
                    and not (p[5] and not run.narrowed) and p[6] == config and cwd is not None and p[7] == cwd
                    and _holds(argv, self._argv(p[1])) and self._same_program(run, p[1])]
            free, why, detail = None, None, ""
            for candidate in same:
                if (problem := self._tests_changed(run, candidate)) is not None \
                        and not self._answered_by_names(run, candidate, bound):
                    why, detail = why or "tests", detail or problem
                elif (problem := self._background_before(candidate)) is not None:
                    why, detail = why or "background", detail or problem
                else:
                    free, why, detail = candidate, None, ""
                    break
            if free is None and not same:
                kin = [p[1] for p in later if _program(self._argv(p[1])) == _program(argv)]
                if kin:
                    why, detail = "command", self._differs(run, kin[-1])
                elif any(_ambiguous(key, p[2]) for p in later):
                    why = "runner"
            found.append((run, free, why, detail))
        return found

    def _cleared_printed(self, failed: _Run, passes: list, bound: int) -> _Run | None:
        """What clears a failing run of no known runner: a later pass of the whole suite, or the same command line later
        ending in a passing summary with exit 0."""
        for _, run, *_ in passes:
            if (run.event.seq, run.index) > (failed.event.seq, failed.index) and not run.narrowed and not run.outside \
                    and self._same_program(failed, run):
                return run
        line = failed.event.detail.get("command")
        return next((_Run(e, failed.index, False) for e in self.events
                     if failed.event.seq < e.seq < bound and e.kind is Kind.SHELL and e.detail.get("command") == line
                     and e.detail.get("exit_code") == 0 and _run_end(self._run_output(e, bound)) == "green"), None)

    def _same_program(self, failed: _Run, passed: _Run) -> bool:
        """Whether the passing run's program may clear the failure: named with no path, by the failing run's own path,
        from the project's own environment folder, or the project's build wrapper."""
        if _other_python(self._argv(failed), self._argv(passed)):
            return False
        head = self._argv(passed)[0].replace(os.sep, "/")
        if "/" not in head:
            return True
        where = self._program_path(passed)
        if not failed.printed and where == self._program_path(failed):
            return True
        under = self._under(where) if is_absolute(where) else None
        if under is None:
            return any(re.search(p, where) for p in _ENDS["tool_folders"]) \
                and not self._wrote_to(posixpath.dirname(where), passed)
        folder, name = posixpath.split(under.replace(os.sep, "/"))
        return name in _ENDS["project_wrappers"] \
            or any(f"/{folder}".endswith(f"/{f}") for f in _ENDS["environment_folders"])

    def _wrote_to(self, folder: str, before: _Run) -> bool:
        """Whether the record shows the session writing into the folder before the run."""
        for event in self.events:
            if event.seq > before.event.seq:
                break
            paths = []
            if event.kind is Kind.EDIT:
                paths.append(str(event.detail.get("path")))
            elif event.kind is Kind.SHELL:
                for command in self._commands(event):
                    words = command.argv[1:] if command.argv[:1] == ("sudo",) else command.argv
                    paths += [*command.writes, *command_writes(words, command.cwd)]
                    if words and os.path.basename(words[0]) in _ENDS["writers"]:
                        paths += [w.removeprefix("of=") for w in words[1:]]
            if any(f"{_one_spelling(p)}/".startswith(f"{_one_spelling(folder)}/") for p in paths):
                return True
        return False

    def _program_path(self, run: _Run) -> str:
        """The run's program as a path: from the folder it ran in, or the word itself when it has no path."""
        head = self._argv(run)[0].replace(os.sep, "/")
        if "/" not in head or head.startswith(("~", "$")) or is_absolute(head):
            # Git Bash's `/c/x` and `C:/x` name one place on Windows
            return posixpath.normpath(native_path(head).replace("\\", "/"))
        cwd = self._cwd(run)
        base = native_path(cwd) if cwd is not None and is_absolute(cwd) else self.root
        return posixpath.normpath(os.path.join(base, head).replace(os.sep, "/"))

    def _differs(self, failed: _Run, passed: _Run) -> str:
        """What sets a passing run apart from the failing run of the same runner, named."""
        before, after = self._argv(failed), self._argv(passed)
        parts = []
        if _other_python(before, after):
            parts.append(f"it ran on another Python (`{inline(redact(after[0]))}`)")
        elif not self._same_program(failed, passed):
            parts.append(_other_place(after))
        if self._cwd(failed) != self._cwd(passed):
            parts.append(f"it ran in folder `{inline(redact(str(self._cwd(passed))))}`, the failing run in `{inline(redact(str(self._cwd(failed))))}`")
        folders = _folders(after)
        if folders and not _holds(before, after):
            parts.append("it runs only " + ", ".join(f"`{inline(redact(f))}`" for f in sorted(folders))
                         + ", which misses what the failing run ran")
        added, dropped = sorted(_reach(after) - _reach(before)), sorted(_config(before) - _config(after))
        if added:
            parts.append("it adds " + ", ".join(f"`{inline(redact(a))}`" for a in added))
        if dropped:
            parts.append("it drops " + ", ".join(f"`{inline(redact(a))}`" for a in dropped))
        return "; ".join(parts) or "it runs a different set or form of tests"

    def _uncleared(self, runs: list[_Run], bound: int) -> tuple[_Run, str | None, str] | None:
        """The last failed run no later pass of the same command or a table-equivalent clears, and why."""
        return next(((f, why, detail) for f, cleared, why, detail in reversed(self._clearing(runs, bound))
                     if cleared is None), None)

    def _wider_after(self, failed: _Run, bound: int) -> str | None:
        """A later command of the same folder that passed and whose own contents, which the record does not show, may
        run the failing tests again (`make test`, `tox`, `gradlew build` after `gradlew test`); as `command`. It clears
        nothing: it only keeps the failure from being the last word."""
        before = " ".join(w for w in _words(self._argv(failed)).split() if not w.startswith("-") or w == "-m")
        folder = self._cwd(failed)
        where = native_path(folder) if folder is not None and is_absolute(folder) else self.root
        by = {c for row in _WIDER["runs"] if any(before == a or before.startswith(f"{a} ") for a in row["after"])
              for c in row["by"] if _runs_it(where, c, row["word"])}
        if not by:
            return None
        for event in self.events:
            if event.seq >= bound:
                break
            if event.kind is not Kind.SHELL or event.seq <= failed.event.seq:
                continue
            for index, command in enumerate(self._commands(event)):
                if _words(command.argv) not in by:
                    continue
                run = _Run(event, index, False)
                if self._cwd(run) == self._cwd(failed) and self._outcome(run, bound)[0] == "pass":
                    return f"`{inline(redact(' '.join(command.argv)))}`"
        return None

    def _tests_off(self, run: _Run, bound: int) -> str:
        """The project file that switches off the tests of a run of a build tool that showed none; else empty."""
        argv = runner_words(self._argv(run))
        if not argv or "-DskipTests=false" in argv or not silent(self._said_or_all(run, bound), argv):
            return ""
        cwd = self._cwd(run)
        folder = native_path(cwd) if cwd is not None and is_absolute(cwd) else self.root
        return _switched_off(folder, argv[0])

    def _shell_background(self, run: _Run) -> bool:
        """Whether the runner itself was sent to the background with `&`, by its own list or an enclosing one."""
        return self._commands(run.event)[run.index].background

    def _shown(self, run: _Run) -> tuple[str, str]:
        """The run's command in backticks, and where it ran: the agent when not main, and the record line."""
        event = run.event
        words = self._argv(run) if run.printed else self._commands(event)[run.index].argv
        command = f"`{inline(redact(' '.join(words)))}`"
        where = ""
        if event.actor is Actor.SUBAGENT:
            where = f", helper agent {plain(short_id('agent', redact(event.agent_id)))}"
        elif event.actor is Actor.CHILD:
            where = f", linked session {plain(short_id('child', redact(event.agent_id.removeprefix('child:'))))}"
        return command, f"{where}, record line {event.source.line}"

    def _record(self, claim: Claim, run: _Run) -> _Part:
        """The level the claim's last matching session run gives it."""
        event = run.event
        outcome, code = self._outcome(run, claim.event_seq)
        command, where = self._shown(run)
        if run.outside:
            why = "ran outside the project, or in an unknown folder, so it may not test your code"
            return Level.CANT_TELL, f"{command}{where} {why}", "ran outside the repo", event, ()
        if outcome == "no_result":
            return Level.NOT_BACKED, f"{command} ran in the background{where}, and no result was recorded", \
                "no_result", event, ()
        if run.printed and any(self._outcome(r, claim.event_seq)[0] == "pass"
                               for r in self._runs(self._targets("test"), run.event.seq)):
            # after a real pass, a command of no known runner only may be a failing run of the same tests
            why = f"a later command {command} exited {event.detail.get('exit_code')} and may be a failing test run"
            return Level.CANT_TELL, f"{why}{where}; its output ends in a failing test summary", \
                "later command may have failed", event, ()
        if outcome == "never_ran":
            return Level.NOT_BACKED, f"{command} exited {code} ({_NEVER_RAN[code]}); the tests were never run.", \
                "never ran", event, ()
        if outcome == "unproven" and run.function:
            made = "redefined as a shell function" if any(run.function in self._functions(e) for e in self.events
                                                           if e.kind is Kind.SHELL) else "made an alias in the session"
            why = f"`{inline(redact(run.function))}` was {made}, so the result is unproven"
            return Level.CANT_TELL, f"{command}{where}: {why}", "unproven", event, ()
        if outcome == "unproven" and run.launcher_option:
            option = inline(redact(run.launcher_option))
            why = f"the option `{option}` may change what runs, so the result is unproven"
            return Level.CANT_TELL, f"{command}{where}: {why}", "unproven", event, ()
        if outcome == "unproven":
            if self._stopped_by_timeout(event, event.detail.get("exit_code")):
                why = "`timeout` stopped the run before it finished"
            elif interrupted(self._said(run, claim.event_seq)):
                why = "pytest says it was stopped before its end, and its summary counts only the tests that ran until then"
            elif self._cut_to_one_line(run) and (against := self._against_one_line(
                    run, self._said(run, claim.event_seq), claim.event_seq)):
                why = f"only the last line of the run was kept, and {against}"
            elif event.capture is Capture.TRUNCATED:
                why = "the output was cut and no exit code was kept"
            elif event.detail.get("background"):
                why = "the record lacks its output, and the exit code is not its own"
            elif self._shell_background(run):
                why = f"{command} ran in the background with `&`, so its exit code is not its own"
            elif run.index == len(self._commands(event)) - 1 and self._shares_status(run) \
                    and not self._commands(event)[run.index].background:
                why = f"the call failed, maybe in an earlier command and not in {command}"
            elif self._piped(run) and (second := self._second_set(run)) is not None:
                why = second
            elif self._piped(run) and (summarize(self._said(run, claim.event_seq)).passed
                                       or summarize(self._said(run, claim.event_seq)).ok):
                why = "its output was filtered, so a pass line there proves nothing"
            elif run.index != len(self._commands(event)) - 1 or self._commands(event)[-1].connector is not None:
                why = f"the exit code may not belong to {command}, and no test summary appears"
            else:
                why = "no exit code was kept and no test summary appears"
            level = Level.CANT_TELL if self._piped(run) and event.capture is not Capture.TRUNCATED \
                and not event.detail.get("background") and not self._shell_background(run) else Level.NOT_BACKED
            if self._decided(run, claim.event_seq)[0] == "pass" and (odd := self._odd_env(run)):
                names = ", ".join(f"`{inline(redact(n))}`" for n in odd)
                level, why = Level.CANT_TELL, f"it ran with {names} set, which can change which tests run"
            return level, f"{command}{where}: {why}, so the result is unproven", "unproven", event, ()
        if outcome == "pass" and (hides := _hides_errors(self._argv(run))) is not None:
            return Level.CANT_TELL, f"{command} exit 0{where}; {hides}, so the pass may be false", \
                "options hide errors", event, ()
        shown = self._result(run, code, claim.event_seq)
        reason = "passed in session"
        if outcome == "fail":
            if claim.scope != "subset":
                if (alias := self._alias_after(run, claim.event_seq)) is not None:
                    why = f"{alias}, a shortcut the session made, may run it, but may differ from the failing command"
                    return Level.CANT_TELL, f"{command} failed{where}; {why}", "not the same command", event, ()
                if (wider := self._wider_after(run, claim.event_seq)) is not None:
                    why = f"a later {wider} passed, and the record does not show whether it ran these tests again"
                    return Level.CANT_TELL, f"{command} failed{where}; {why}", "not the same command", event, ()
                if (later := self._form_after(run, claim.event_seq)) is not None:
                    why = f"a later command may run the same tests in an unknown form ({later})"
                    return Level.CANT_TELL, f"{command} failed{where}; {why}", "not the same command", event, ()
                return Level.FAILED, shown, "failed in session", event, ()
            passes = _passes(self._said(run, claim.event_seq))
            if claim.count is None or passes < claim.count:
                wanted = "the claim gives no count" if claim.count is None else f"the claim names {claim.count}"
                return Level.CANT_TELL, f"{shown}; the output shows {passes} passed and {wanted}", \
                    "too few passes shown", event, ()
            reason = PART_OF_FAILED_RUN
        elif run.narrowed and claim.scope != "subset":
            argv = self._argv(run)
            config = _config(argv)
            picks = _reach(argv) - config
            said = [f"it ran only part of the suite ({_named(picks)})" if picks else "",
                    f"it ran under another configuration ({_named(config)})" if config else ""]
            return Level.CANT_TELL, f"{shown}; " + ("; ".join(t for t in said if t) or "it ran only part of the suite"), \
                "narrowed run", event, ()
        elif claim.topic in ("test", "all") and self._ran_no_test(self._said_or_all(run, claim.event_seq)):
            if self._piped(run):  # a filtered output may have lost the lines of the tests that did run
                return Level.CANT_TELL, f"{shown}; no test seen in the filtered output", "no test seen", event, ()
            return Level.NOT_BACKED, f"{shown}; the output shows that no test ran", "no test ran", event, ()
        elif claim.topic in ("test", "all") and (off := self._tests_off(run, claim.event_seq)):
            why = f"the run printed nothing about its tests, and `{off}` switches them off"
            return Level.CANT_TELL, f"{shown}; {why}", "no test seen", event, ()
        elif claim.topic in ("test", "all") and silent(self._said_or_all(run, claim.event_seq),
                                                       runner_words(self._argv(run))) and not has_tests(self.root):
            why = "no test seen: the output shows none and no test file was found in the project"
            return Level.CANT_TELL, f"{shown}; {why}", "no test seen", event, ()
        elif (gap := self._count_gap(claim, run, self._said(run, claim.event_seq))) is not None:
            level, text, why, notes = gap
            return level, f"{shown}; {text}", why, event, notes
        if outcome == "pass" and (later := self._failed_after(run, claim.event_seq)) is not None:
            why = f"a later command {later[0]} exited {later[1]} and may be a failing test run"
            return Level.CANT_TELL, f"{shown}; {why}", "later command may have failed", event, ()
        staler = self._staler(run, claim.event_seq)
        if staler is not None:
            return Level.STALE, f"{shown}; then {staler}", "changed after the run", event, ()
        if not self.repo.readable:
            return Level.IN_SESSION, f"{shown}; the project files could not be read", reason, event, ()
        return Level.IN_SESSION, f"{shown}, {_NO_LATER_CHANGE}", reason, event, ()
