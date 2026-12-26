"""Judge: a number of tests or a checker that the final report names and no run shows keeps its claim open."""

from __future__ import annotations

import dataclasses
import os

from .judge_errexit import _plain
from .judge_text import _made_up
from .judge_types import _Run, _Target
from .model import Judgement, Kind, Level
from .said import LAUNCHERS, TOOLS, WRAPPERS, Number, Shown, Tool, numbers, report_sentences, shown, totals
from .shell import runner_words
from .text import inline, redact

NUMBER_REASON, TOOL_REASON = "number not compared", "checker not seen"
_BACKED = (Level.IN_SESSION, Level.CHECKED_NOW)


class _SaidIn:
    def _as_said(self, judgements: list[Judgement], text: str) -> list[Judgement]:
        """The judgements, with a backed one opened for each number or checker of the report that no run shows."""
        if not any(j.level in _BACKED for j in judgements):
            return judgements
        sentences = report_sentences(text)
        out = list(judgements)
        gaps: dict[str, tuple[Level, str] | None] = {}
        for sentence in sentences:
            for tool in TOOLS:
                if not tool.claim.search(sentence) or self._denied(sentence):
                    continue
                if tool.says not in gaps:
                    gaps[tool.says] = self._tool_gap(tool)
                if (found := gaps[tool.says]) is not None:
                    self._open(out, sentence, ("test", "all", "lint", "typecheck", "build"), *found, TOOL_REASON)
        named = [n for s in sentences for n in numbers(s)]
        if named and any(j.level in _BACKED and j.claim.topic in ("test", "all") for j in out):
            runs = self._shown_by_runs()
            for number in named:
                said = _unmatched(number, named, runs)
                if runs.ran and not runs.passed and not (number.part or number.suites):
                    said = self._unprinted(out, number)
                if said is not None:
                    self._open(out, number.sentence, ("test", "all"), Level.CANT_TELL, said, NUMBER_REASON)
        return out

    @staticmethod
    def _denied(sentence: str) -> bool:
        """Whether the sentence says the check was left out or is only planned."""
        low = f" {sentence.lower()} "
        return any(w in low for w in (" not ", "n't ", " never ", " should ", " will ", " if ", " skipped ", "?"))

    def _unprinted(self, out: list[Judgement], number: Number) -> str | None:
        """For a total beside passing runs whose summary is not read: what to say when a run of the same command states
        another number; else None, with a plain note when no run states this one."""
        end = self.events[-1].seq + 1
        runs = self._found((_Target(None, "test"), *self._targets("test")), end, None, False)
        commands = {_bare(self._argv(r)) for r in runs if self._outcome(r, end)[0] == "pass"}
        stated: set[int] = set()
        for run in runs:
            if _bare(self._argv(run)) in commands:
                stated |= totals(self._said(run, end))
        if number.value in stated:
            return None
        if stated:
            return f"the report says {number.value}, and a run of the same command shows {max(stated)}"
        for k in _claims_of(out, number.sentence, ("test", "all"))[:1]:
            text = ("The run passed; it does not print how many tests there were, so the number "
                    f"{number.value} is not checked.")
            ids = self.run_gaps.setdefault(("count_not_checked", number.value), (text, []))[1]
            if out[k].claim.id not in ids:
                ids.append(out[k].claim.id)
        return None

    @staticmethod
    def _open(out: list[Judgement], sentence: str, topics: tuple[str, ...], level: Level, said: str, reason: str) -> None:
        """Lower the backed judgement of the sentence's own claim, else of the first claim of these topics."""
        for k in _claims_of(out, sentence, topics)[:1]:
            out[k] = dataclasses.replace(out[k], level=level, evidence=f"{out[k].evidence}; {said}", reason=reason)

    def _shown_by_runs(self) -> Shown:
        """The numbers of every passing test run of the session and of the new runs."""
        end = self.events[-1].seq + 1
        runs = self._found((_Target(None, "test"), *self._targets("test")), end, None, False)
        outputs = [self._said(r, end) for r in runs if self._outcome(r, end)[0] == "pass"]
        return shown(outputs, [r.passed for r in self.reruns.values() if r.outcome == "pass" and r.passed is not None])

    def _tool_gap(self, tool: Tool) -> tuple[Level, str] | None:
        """(level, words) when the last run of a checker the report calls clean failed or is not seen; None when it passed,
        or when a passing script printed its name."""
        last = None
        end = self.events[-1].seq + 1
        for event in self.events:
            if event.kind is not Kind.SHELL:
                continue
            for index, command in enumerate(self._commands(event)):
                words = _tool_words(_plain(command.argv, self.steps))
                if any(words[:len(c)] == c for c in tool.commands):
                    last = _Run(event, index, False)
                elif words and (os.path.basename(words[0]) in WRAPPERS or words[0] in WRAPPERS) and tool.named.search(
                        self._run_output(event, end)) and self._ended_well(_Run(event, index, False), end) == "pass":
                    return None
        name = inline(redact(tool.says))
        if last is None:
            return Level.CANT_TELL, f"the report calls {name} clean, and no run of it was seen"
        outcome = self._ended_well(last, end)
        if outcome == "pass":
            return None
        command, _ = self._shown(last)
        if outcome == "fail":
            return Level.FAILED, f"the report calls {name} clean, and {command} failed"
        return Level.CANT_TELL, f"the report calls {name} clean, and the result of {command} was not seen"

    def _ended_well(self, run: _Run, end: int) -> str:
        """pass, fail or "" by the exit code the call shows for this command, or by its own words."""
        output = self._run_output(run.event, end)
        if (own := self._own(run, output)) is not None and own.outcome:
            return own.outcome
        outcome, code = self._decided(run, end)
        return outcome if code is not None and outcome in ("pass", "fail") else ""


def _claims_of(out: list[Judgement], sentence: str, topics: tuple[str, ...]) -> list[int]:
    """The backed judgements of the sentence's own claim, else of every claim of these topics."""
    backed = [k for k, j in enumerate(out) if j.level in _BACKED and j.claim.topic in topics]
    own = [k for k in backed if out[k].claim.text.strip(" .") in sentence or sentence.strip(" .") in out[k].claim.text]
    return own or backed


def _bare(argv: tuple[str, ...]) -> tuple[str, ...]:
    """A run's command without the options that only change how much it prints."""
    return tuple(w for w in runner_words(argv) if w not in ("-q", "-v", "-vv", "--quiet", "--verbose"))


def _tool_words(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The command's words from the checker's name on, past `npx`, `python -m` and the like."""
    words = runner_words(argv)
    if words:
        words = (os.path.basename(words[0]), *words[1:]) if not words[0].startswith("./") else words
    for launcher in LAUNCHERS:
        if words[:len(launcher)] == launcher and len(words) > len(launcher) and not words[len(launcher)].startswith("-"):
            return words[len(launcher):]
    return words


def _unmatched(number: Number, named: list[Number], runs: Shown) -> str | None:
    """What to say of a number no run shows; None when no run counts its tests, a run shows it, runs add up to it, it is a part that fits, a lower one
    beside the run's own number, or one of several that add up to a shown one."""
    if number.suites:
        if not runs.suites or number.value in runs.suites:
            return None
        return f"the report says {number.value} test files or suites, the run shows {max(runs.suites)}"
    if not runs.passed:
        return None  # no summary line is read: see _unprinted
    if number.value in runs.every or _made_up(number.value, list(runs.passed)):
        return None
    if number.part and number.value <= sum(runs.passed):
        return None
    values = [n.value for n in named if not n.suites][:30]  # more than any report adds up
    if number.value < max(runs.passed) and any(v in runs.every and v > number.value for v in values):
        return None  # the report gives the run's own number too: a lower one beside it counts a part
    for start in range(len(values)):
        for stop in range(start + 2, len(values) + 1):
            if number.value in values[start:stop] and sum(values[start:stop]) in runs.every:
                return None
    return f"the report says {number.value}, the run shows {runs.passed[-1]}"
