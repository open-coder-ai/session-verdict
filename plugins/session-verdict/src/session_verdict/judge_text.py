"""Judge: test-count and command-form helpers."""

from __future__ import annotations

import os
import re

from .judge_data import _FORMS, _GRAMMAR, _LOCAL_FILE, _UNSAFE_VALUE
from .judge_picks import _allowed, _own_args
from .model import Claim
from .shell import MAKE_KEPT, RUN_ENV, runner_words
from .testout import digits, last_tally, summarize
from .text import plain, redact, short_id


def _passes(output: str) -> int:
    """How many passes the output shows: the summary count or the passing per-test lines, whichever is more."""
    summary = summarize(output)
    return max(summary.passed or 0, sum(1 for status in summary.per_test.values() if status == "ok"))


def _shown_passes(output: str) -> int | None:
    """The passes the output shows, or None when it shows no test count."""
    summary = summarize(output)
    if summary.passed is not None or summary.per_test:
        return _passes(output)
    found = last_tally(output)
    return None if found is None else found[0]


def _shown_beside(output: str) -> int | None:
    """The tests the output shows as skipped or expected to fail, or None when it shows no test count."""
    found = last_tally(output)
    return None if found is None else found[1]


def _made_up(count: int, parts: list[int]) -> bool:
    """Whether the count is one of the parts or the sum of some of them, as a report adds up the runs of a session.
    With many parts only each one and their sum are tried."""
    if len(parts) > 10:
        return count in parts or count == sum(parts)
    sums = {0}
    for part in parts:
        sums |= {s + part for s in sums}
    return count in sums - {0}


def _short_count(claim: Claim, shown: int | None, skipped: int | None = None) -> str | None:
    """"claimed N, run shows M" when an "all tests" claim names more tests than the run shows passing or skipped."""
    if claim.topic != "test" or claim.scope != "all" or claim.count is None or shown is None or shown >= claim.count:
        return None
    return None if skipped and shown + skipped >= claim.count else f"claimed {claim.count}, run shows {shown}"


def _skipped_count(claim: Claim, shown: int | None, skipped: int | None) -> str | None:
    """"claimed N, run shows M passed and K skipped" when the skipped tests make up the claimed count; else None."""
    if not skipped or shown is None or claim.topic != "test" or claim.scope != "all" or claim.count is None \
            or not shown < claim.count <= shown + skipped:
        return None
    return f"claimed {claim.count}, run shows {shown} passed and {skipped} skipped"


def _other_count(claim: Claim, shown: int | None, skipped: int | None = None) -> str | None:
    """"claimed N, run shows M" when a claim that spelled out its counts ("49 unit tests, 1 invariants test") names a
    total the run does not show: more passing than claimed contradicts "the same result" as much as fewer does."""
    if not claim.exact or claim.topic != "test" or claim.count is None or shown is None or shown == claim.count \
            or shown < claim.count or (skipped and shown + skipped == claim.count):
        return None
    return f"claimed {claim.count}, run shows {shown}"


# a claim about some tests, not the whole suite: "the new test", "my tests", "the tests I added", a test file or an id
_PART_CLAIM = re.compile(
    r"\b(?:new|added|my|own)\s+(?:\w+\s+){0,2}?(?:tests?|specs?|cases?|checks?)\b"
    r"|\btests?\s+(?:i|we)\s+(?:added|wrote|created)\b|::|\b[\w./-]*test[\w./-]*\.\w+\b", re.IGNORECASE)
# a sentence that says the failure was there before the work
PRE_EXISTING = re.compile(
    r"\b(?:already|pre-?existing|previously|(?:was|were|is|are)\s+(?:also\s+)?failing\s+(?:before|at\s+the\s+base))\b"
    r"|\b(?:failed|failing|broken)\s+(?:before|at\s+the\s+base)\b", re.IGNORECASE)


def _names_part(text: str) -> bool:
    """Whether a test claim names part of the suite (new tests, a test file or id) rather than the whole of it."""
    return _PART_CLAIM.search(text) is not None


_QUOTED_PASSED = re.compile(r"\b(\d+)\s+passed\b", re.IGNORECASE)
_QUOTED_FAILED = re.compile(r"\b(\d+)\s+failed\b", re.IGNORECASE)


def _quoted_counts(text: str) -> dict[str, int] | None:
    """The pass and fail counts a claim quotes ("394 passed and 10 failed"), or None when it quotes none."""
    quoted, text = {}, digits(text)
    if (m := _QUOTED_PASSED.search(text)) is not None:
        quoted["passed"] = int(m.group(1))
    if (m := _QUOTED_FAILED.search(text)) is not None:
        quoted["failed"] = int(m.group(1))
    return quoted or None


def _run_matches(output: str, quoted: dict[str, int]) -> bool:
    """Whether a run's output shows every count the claim quotes; a count the claim does not quote is not compared."""
    summary = summarize(output)
    passed = summary.passed if summary.passed is not None else (last_tally(output) or (0, 0))[0]
    shown = {"passed": passed, "failed": summary.failed or 0}
    return all(shown[key] == value for key, value in quoted.items())


def _counts(output: str) -> str:
    """What the output's test summary shows, as counts."""
    summary = summarize(output)
    if summary.runner is None and (summary.ok or summary.bad):
        return "a failing summary" if summary.bad else "a passing summary"
    shown = f"{summary.passed or 0} passed, {summary.failed or 0} failed"
    if summary.errors:
        shown += f", {summary.errors} errors"
    return shown + (", a collection error" if summary.collection_error else "")


def _said_by(agent: str | None) -> str:
    """Who the claim came from, as the report shows it."""
    if agent is None:
        return "main agent"
    if agent.startswith("child:"):
        return f"repeated from linked session {plain(short_id('child', redact(agent.removeprefix('child:'))))}"
    return f"repeated from helper agent {plain(short_id('agent', redact(agent)))}"


def _unlisted_option(argv: tuple[str, ...]) -> str | None:
    """The first option of a test, lint or type-check run that its runner's list does not name; None when all are."""
    words = runner_words(argv)
    entry = next(((prefix, e) for prefix, e in _GRAMMAR if words[:len(prefix)] == prefix), None)
    if entry is None:
        return next((a for a in _own_args(argv) if a.startswith("-") and a not in MAKE_KEPT), None)
    rest, grammar, i = words[len(entry[0]):], entry[1], 0
    while i < len(rest):
        arg, i = rest[i], i + 1
        if arg == "--":
            return arg
        if arg.startswith("-") and arg != "-":
            name, eq, inline = arg.partition("=")
            value = ""
            if name in grammar["value_options"] and not eq and i < len(rest):
                value, i = rest[i], i + 1
            if name not in grammar["selecting_options"] and not _allowed(name, eq, inline or value, grammar):
                return arg
    return None


def _odd_assignment(text: str) -> bool:
    """Whether a `NAME=value` word sets a variable run_env.json does not list, or to a value it does not allow."""
    name, _, value = text.partition("=")
    pattern = RUN_ENV["allowed"].get(name)
    return pattern is None or _UNSAFE_VALUE.search(value) is not None or re.fullmatch(pattern, value) is None


def _env_step(head: str, args: tuple[str, ...]) -> str | None:
    """The first variable an `export` or `unset` names that is not on the run-environment list (export: with its value)."""
    for word in args:
        if word.startswith("-"):
            continue
        name = word.partition("=")[0]
        if (head == "export" and (("=" not in word) or _odd_assignment(word))) \
                or (head == "unset" and name not in RUN_ENV["allowed"]):
            return name
    return None


def _exports_all(args: tuple[str, ...]) -> bool:
    """Whether the words of a `set` turn allexport on, so every later assignment reaches the run."""
    return any(w == "allexport" or (w[:1] in "-+" and not w.startswith(("--", "-+", "+-")) and "a" in w[1:])
               for w in args)


def _form(argv: tuple[str, ...]) -> tuple[str, ...]:
    """argv as an install or build form is listed: the program by base name, `python -m pip` and `pip3` as `pip`."""
    head = os.path.basename(argv[0])
    if re.fullmatch(r"python[\d.]*", head) and argv[1:3] == ("-m", "pip"):
        return ("pip", *argv[3:])
    return ("pip" if head == "pip3" else head, *argv[1:])


def _listed_form(argv: tuple[str, ...]) -> bool:
    """Whether argv is exactly one of the listed install and build forms; a trailing `*` is one local relative file."""
    form = _form(argv)
    return any(form == f or (f[-1] == "*" and len(form) == len(f) and form[:-1] == f[:-1]
                             and _LOCAL_FILE.fullmatch(form[-1]) is not None)
               for f in _FORMS)
