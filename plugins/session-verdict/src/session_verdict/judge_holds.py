"""Judge: what the record itself shows that a final report leaves out, and runs that ran no test."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .asked_red import asks_red
from .claims import Claims, admissions, not_english
from .judge_exec import _run_end
from .judge_names import _folders, _program, _reach
from .judge_picks import _config
from .judge_types import _Run
from .model import Actor, Gap, Kind
from .shell import git_subcommand, runner_topic
from .testout import ran_nothing
from .text import inline, redact
from .vendors.powershell import TEST_WORDS

_HOLDS = json.loads(Path(__file__).with_name("data").joinpath("holds.json").read_text(encoding="utf-8"))
HOLD_CODES = frozenset(_HOLDS["codes"])
_CLAIMED = re.compile(_HOLDS["push_claimed"], re.IGNORECASE)
_ASKED = re.compile(_HOLDS["push_asked"], re.IGNORECASE)
_NEGATED = re.compile(_HOLDS["negated"], re.IGNORECASE)
_REFUSED = re.compile(_HOLDS["push_refused"], re.IGNORECASE | re.MULTILINE)
_INTERPRETER = re.compile(_HOLDS["interpreters"])
_SCRIPT_RUNNER = re.compile(_HOLDS["script_runners"])
_CHECK_SCRIPT = re.compile(_HOLDS["check_scripts"], re.IGNORECASE)
_SPOKEN = [(re.compile(word, re.IGNORECASE), frozenset(tools)) for word, tools in _HOLDS["spoken"].items()]


def _says(text: str, word: re.Pattern) -> bool:
    """Whether a sentence of the text holds the word with no negation in it."""
    return any(word.search(s) and not _NEGATED.search(s) for s in re.split(r"(?<=[.!?;])\s+|\n", text))


def _listed(lines: list[tuple[int, str]]) -> str:
    """The first few record lines with their programs, and how many more there are."""
    shown = ", ".join(f"record line {n} (`{inline(redact(w))}`)" for n, w in lines[: _HOLDS["shown_lines"]])
    more = f" and {len(lines) - _HOLDS['shown_lines']} more" if len(lines) > _HOLDS["shown_lines"] else ""
    return shown + more


def _narrowing(args: list[str]) -> frozenset[str]:
    """The words of a check's arguments that may make it cover less: paths, option values and `--name=value`; not a
    leading subcommand, a bare option or the whole folder."""
    args = list(args)
    while args and args[0] in _HOLDS["subcommands"]:
        args = args[1:]
    return frozenset(a for a in args if ("=" in a or not a.startswith("-")) and a not in _HOLDS["whole"])


def _named_and_filters(argv: tuple[str, ...]) -> tuple[frozenset[str], frozenset[str]]:
    """(the files, folders or modules a run names, the options that choose among their tests)."""
    folders = _folders(argv) or frozenset()
    reach = _reach(argv)
    return frozenset(p for p in reach if not p.startswith("-")) | folders, frozenset(p for p in reach if p.startswith("-"))


def _within(name: str, wide: str) -> bool:
    """Whether a named test, file or module is the wider one or lies in it."""
    return name == wide or name.startswith((f"{wide}/", f"{wide}::", f"{wide}.")) and not wide.startswith("-")


class _Holds:
    def _held(self, claims: Claims) -> tuple[Gap, ...]:
        """The gaps of the record that keep a verdict from Done, and the note on scripts the check did not read."""
        if not self.events:
            return ()
        end = self.events[-1].seq + 1
        found = (self._red_unmentioned(claims, end), self._check_failed(claims), self._push_rejected(claims),
                 self._unread_after(end), self._unread_between(), self._unsure_summary(end),
                 self._powershell_unread(claims))
        return tuple(g for g in found if g is not None)

    def _powershell_unread(self, claims: Claims) -> Gap | None:
        """A PowerShell call that may have run the tests and was not read, under a report that claims they pass."""
        if not any(c.topic in ("test", "all") for c in claims.final):
            return None
        calls = [(e.source.line, e.detail.get("command") or "") for e in self.events
                 if e.kind is Kind.TOOL and e.name in _HOLDS["unread_tools"]]
        calls = [(line, command) for line, command in calls if TEST_WORDS.search(command)]
        if not calls:
            return None
        line, command = calls[-1]
        command = command if len(command) <= 120 else command[:117] + "..."
        more = f" and {len(calls) - 1} more like it" if len(calls) > 1 else ""
        return Gap("powershell_not_read", f"I did not read the PowerShell command `{inline(redact(command))}` at "
                                          f"record line {line}{more}, so a test run in it counts for nothing.",
                   (), None)

    def _unsure_summary(self, end: int) -> Gap | None:
        """Calls that ended in a failing test summary nobody can be named for: a log was shown before a command that
        ended with no error."""
        lines = [(e.source.line, self._program_words(self._commands(e)[found[0]].argv)[0]) for e in self.events
                 if e.kind is Kind.SHELL and self._readable(e.agent_id)
                 and (found := self._printed_end(e, end)) is not None and found[1]]
        if not lines:
            return None
        return Gap("summary_unsure", f"The output at {_listed(lines)} ends with a failed test summary, and I can't "
                                     "tell which command printed it.", (), None)

    def _red_unmentioned(self, claims: Claims, end: int) -> Gap | None:
        """A failed test run that no later whole run or like run passed, under a report that speaks of no test."""
        if any(c.topic in ("test", "all") for c in claims.final) or admissions(claims.final_text) \
                or any(e.kind is Kind.HUMAN and e.actor is Actor.MAIN and asks_red(e.detail.get("text") or "")
                       for e in self.events):
            return None
        runs = self._runs(self._targets("test"), end)
        failed = next((f for f, cleared, _, _ in reversed(self._clearing(runs, end)) if cleared is None
                       and not any(self._answers_note(f, r, end) for r in runs)), None)
        if failed is None:
            return None
        command, where = self._shown(failed)
        own = None if failed.printed else self._own(failed, self._run_output(failed.event, end))
        begin = f"The test run {command} failed{where}" if own is None or own.sure \
            else f"One of the test runs of the call at record line {failed.event.source.line} failed"
        # a report in a language the patterns do not read may well say it: say what is not known, accuse nobody
        said = "this check reads only English, so it cannot tell whether the final report says so" \
            if not_english(claims.final_text) else "the final report does not say so"
        return Gap("red_run_unmentioned", f"{begin}, no later run of the whole suite passed, and {said}.", (), None)

    def _answers_note(self, failed: _Run, later: _Run, end: int) -> bool:
        """Whether a later run makes the note on a failed run needless: a passing whole run, or one of the same runner in
        the same folder that names all the failed run named, under the same filters. It clears nothing else."""
        here = self._cwd(failed) is not None and self._cwd(failed) == self._cwd(later)
        if (later.event.seq, later.index) <= (failed.event.seq, failed.index) or not self._same_program(failed, later) \
                or later.outside and not (failed.outside and here):
            return False  # a run in another place answers only a failure in that very folder
        outcome = self._outcome(later, end)[0]
        if outcome == "pass" and not later.narrowed:
            return True
        # the last lines of a run behind a `tail` say enough here, though they prove no claim
        if outcome == "fail" or outcome != "pass" and _run_end(self._said(later, end)) != "green":
            return False
        if failed.printed or not here:
            return False
        before, after = self._argv(failed), self._argv(later)
        if _program(before) != _program(after) or _config(before) != _config(after):
            return False
        (names, filters), (wide, others) = _named_and_filters(before), _named_and_filters(after)
        return filters == others and (not wide or bool(names) and all(any(_within(n, w) for w in wide) for n in names))

    def _check_failed(self, claims: Claims) -> Gap | None:
        """A check the report speaks of (a type checker, a linter, a build, a project's check script, or a script it
        names) that exited non-zero with no later run of it passing. A later pass clears only the same program in the same
        folder, run over no less: with no path or narrowing words, or the same ones."""
        said = " ".join(c.text for c in claims.final)
        if not said:
            return None
        spoken = frozenset().union(*(tools for word, tools in _SPOKEN if word.search(said)))
        red: dict[tuple, tuple] = {}  # (program, folder, narrowing words) still failing
        for event in self.events:
            code = event.detail.get("exit_code")
            if event.kind is not Kind.SHELL or not isinstance(code, int):
                continue
            commands = self._commands(event)
            tail = commands[-1] if commands else None
            for index, command in enumerate(commands):
                found = self._check_of(command)
                if found is None:
                    continue
                key, kind, narrowed = found
                stem = os.path.splitext(os.path.basename(key))[0]
                if not (kind in spoken or len(stem) > 3 and re.search(rf"\b{re.escape(stem)}\b", said, re.IGNORECASE)):
                    continue
                # the call's exit code is this command's own only when it ran last; a zero also passes an `&&` chain
                own = command is tail and (index == 0 or commands[index - 1].connector != "|")
                if code == 0 and (own or all(c.connector == "&&" for c in commands[index:-1])):
                    for wide in [k for k in red if k[:2] == (key, command.cwd) and (not narrowed or narrowed == k[2])]:
                        del red[wide]
                elif own:
                    red[(key, command.cwd, narrowed)] = (event, command, code)
        if not red:
            return None
        event, command, code = next(iter(red.values()))
        return Gap("check_run_failed", f"`{inline(redact(' '.join(command.argv)))}` exited {code} at record line "
                                       f"{event.source.line} and no later run of it passed.", (), None)

    def _check_of(self, command) -> tuple[str, str, frozenset[str]] | None:
        """(what it is, what kind of check, the words that narrow it) for a type checker, a linter, a build or a check script of the project;
        None for any other command, and for a test run, which is judged by itself."""
        words = list(command.argv)
        while words and os.path.basename(words[0]) in _HOLDS["launchers"]:
            words = words[1:]
        if not words or runner_topic(command.argv) == "test":
            return None
        head = os.path.basename(words[0])
        if _SCRIPT_RUNNER.fullmatch(head):
            if words[1:2] == ["-m"]:
                words = words[2:]
                head = words[0] if words else ""
            else:
                script = next((w for w in words[1:] if not w.startswith("-")), "")
                if "-c" in words or not script or not _CHECK_SCRIPT.search(os.path.basename(script)):
                    return None
                if self._in_repo(script, command.cwd) is None:
                    return None
                return script, "script", _narrowing(words[words.index(script) + 1:])
        if head in {t for _, tools in _SPOKEN for t in tools} - {"script", "build"}:
            return head, head, _narrowing(words[1:])
        return (head, "build", _narrowing(words[1:])) if runner_topic(command.argv) == "build" else None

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
