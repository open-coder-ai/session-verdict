"""Judge: what a command line runs and whether it narrows a test run."""

from __future__ import annotations

import os
import posixpath
import re

from .judge_data import (
    _CANON,
    _GRAMMAR,
    _HIDING,
    _HIDING_DEFAULT,
    _SCRIPTS,
    _TEST_WORDS,
    _TOOL_LAUNCHERS,
    _TOOLS,
    _tokens,
)
from .judge_picks import _loose, _picked, _positional, _selection, _selects
from .judge_types import _Target
from .shell import runner_name, runner_topic, runner_words
from .text import inline, redact


def _names_runner(argv: tuple[str, ...], program: tuple[str, ...]) -> bool:
    """Whether argv holds the runner's name as a whole word, `name:suffix` or `-mname`; a package script by `test*`."""
    words = [os.path.basename(w) for w in argv]
    if len(program) == 2 and program[0] in ("npm", "yarn", "pnpm", "bun"):
        return words[0] == program[0] and any(w.startswith("test") for w in words[1:])
    if len(program) == 2:
        return program[0] in words and program[1] in words[words.index(program[0]) + 1 :]
    name = program[-1]
    return any(w == name or w.startswith(f"{name}:") or w == f"-m{name}" for w in words)


def _hides_errors(argv: tuple[str, ...]) -> str | None:
    """Why an exit 0 of a lint or type-check run proves nothing: an option forces it, or switches rules off or picks only
    some, by the tool's own long and short flags (`data/narrowing.json` `hiding_options`); None for a test run, no such
    option, or `--extend-select` and `--fix`, which add rules or repair."""
    if runner_topic(argv) in (None, "test"):
        return None
    tool = next((w for w in (os.path.basename(a).removesuffix(".exe") for a in argv[:5]) if w in _HIDING), None)
    options = _HIDING[tool] if tool is not None else _HIDING_DEFAULT
    for k, arg in enumerate(argv[1:], 1):
        if arg == "--":
            break
        name = arg.partition("=")[0]
        if name in options.get("outside_config", ()):
            # a configuration file the repo does not hold (`/dev/null`, an absolute or parent path) can switch rules off
            value = arg.partition("=")[2] if "=" in arg else (argv[k + 1] if k + 1 < len(argv) else "")
            if re.match(r"(?:[/\\~$]|\.\.|[A-Za-z]:)", value) or not value:
                return f"`{inline(redact(name))}` reads rules from a file outside the project"
        # a bundle of short flags (`-eq`) holds each of its letters
        letters = {f"-{c}" for c in arg[1:]} if re.fullmatch(r"-[A-Za-z]+", arg) else set()
        if name in options["exit_zero"] or letters & options["exit_zero"]:
            return f"`{inline(redact(name))}` makes it exit 0 whatever it finds"
        if name in options["rule_selection"] or letters & options["rule_selection"]:
            return f"`{inline(redact(name))}` switches rules off or runs only some of them"
    return None


def _names_test(argv: tuple[str, ...]) -> bool:
    """Whether a non-option word of argv holds a test runner's or a test script's name as a part."""
    return any(t in _TEST_WORDS for w in argv if not w.startswith("-") for t in _tokens(os.path.basename(w)))


def _other_place(argv: tuple[str, ...]) -> str:
    """What to say of a passing run whose program was named by a path that may not clear a failure."""
    return f"it runs `{inline(redact(argv[0]))}`, a program from another place than the failing run's"


def _python(argv: tuple[str, ...]) -> str:
    """The Python version a command names (`python3.10` is "3.10"), or empty when it names none."""
    found = re.fullmatch(r"python(\d+\.\d+)(?:\.exe)?", os.path.basename(argv[0])) if argv else None
    return found.group(1) if found else ""


def _other_python(first: tuple[str, ...], second: tuple[str, ...]) -> bool:
    """Whether two commands name two different Python versions, so that a pass on one says nothing of the other."""
    return bool(_python(first) and _python(second)) and _python(first) != _python(second)


def _named(found) -> str:
    """The words in backticks, sorted."""
    return ", ".join(f"`{inline(redact(a))}`" for a in sorted(found))


def _folders(argv: tuple[str, ...]) -> frozenset[str] | None:
    """The whole-suite folders (`tests`) a path runner's run names; None for a runner whose arguments are not paths."""
    words = runner_words(argv)
    entry = next(((prefix, e) for prefix, e in _GRAMMAR if words[:len(prefix)] == prefix), None)
    if entry is None or entry[1]["positionals"] != "paths":
        return None
    found: set[str] = set()
    _picked(words[len(entry[0]):], entry[1], None, True, found)
    return frozenset(found)


def _holds(failed: tuple[str, ...], passed: tuple[str, ...]) -> bool:
    """Whether the passing run's folders hold all the failing run's paths: a bare run covers any, a folder only its own."""
    named = _folders(passed)
    if not named:
        return True
    before, reach = _folders(failed) or frozenset(), _reach(passed)
    paths = {p for p in _reach(failed) if not p.startswith("-")}
    inside = [p for p in paths if p not in reach and not any(
        posixpath.normpath(p.partition("::")[0]).startswith(f"{f}/") or posixpath.normpath(p.partition("::")[0]) == f
        for f in named)]
    return bool(before or paths) and before <= named and not inside


def _bare(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The runner's words with a tool launcher dropped (`npx jest` is `jest`) when a known runner follows it."""
    words = runner_words(argv)
    for launcher in _TOOL_LAUNCHERS:
        if words[:len(launcher)] == launcher and runner_name(words[len(launcher):]) is not None:
            return runner_words(words[len(launcher):])
    return words


def _unknown_option(rest: tuple[str, ...], grammar: dict) -> bool:
    """Whether a strict runner's arguments hold an option its grammar does not list, so the run is its own kind."""
    known = {*grammar["harmless_options"], *grammar["harmless_value_options"], *grammar["selecting_options"],
             *grammar["value_options"], "--"}
    i = 0
    while i < len(rest):
        arg, i = rest[i], i + 1
        if arg == "--":
            return False
        if arg.startswith("-") and arg != "-":
            name, eq, _ = arg.partition("=")
            if name not in known:
                return True
            i += name in grammar["value_options"] and not eq
    return False


def _identity(argv: tuple[str, ...]) -> tuple[tuple[str, ...], int]:
    """Who a run is and how wide its goal: the runner (launcher, harmless options and `run` dropped), and its rank."""
    words = _bare(argv)
    entry = next(((prefix, e) for prefix, e in _GRAMMAR if words[:len(prefix)] == prefix), None)
    if entry is not None and entry[1].get("strict"):
        prefix, grammar = entry
        if _unknown_option(words[len(prefix):], grammar):
            return ("exact", *words), 0
        ladder = grammar.get("goals", {}).get("ladder", ())
        return tuple(grammar.get("family", " ".join(prefix)).split()), \
            max((ladder.index(w) + 1 for w in words[1:] if w in ladder), default=0)
    words = runner_name(words) or words[:1]
    ident = tuple(w for k, w in enumerate(words) if not (k == 1 and w == "run"))
    return _CANON.get(ident, ident), 0


def _program(argv: tuple[str, ...]) -> tuple[str, ...]:
    """Which runner a run is, whatever its options: the launcher, `run` and the options dropped."""
    words = _bare(argv)
    entry = next(((prefix, e) for prefix, e in _GRAMMAR if words[:len(prefix)] == prefix), None)
    if entry is not None and entry[1].get("strict"):
        return tuple(entry[1].get("family", " ".join(entry[0])).split())
    words = runner_name(words) or words[:1]
    ident = tuple(w for k, w in enumerate(words) if not (k == 1 and w == "run"))
    return _CANON.get(ident, ident)


def _ambiguous(first: tuple[str, ...], second: tuple[str, ...]) -> bool:
    """Whether two runners may run the same tests: a package script (`npm test`) and a script or a node tool."""
    return first != second and (first in _SCRIPTS or second in _SCRIPTS) \
        and first in _SCRIPTS | _TOOLS and second in _SCRIPTS | _TOOLS


def _reach(argv: tuple[str, ...]) -> frozenset[str]:
    """What a run picks of its runner's suite: its grammar's selection, else its positional arguments."""
    picked = _selection(argv)
    if picked is None:
        if runner_topic(argv) == "test":
            return _loose(argv)
        # for a linter or a type checker `.` is everything under the folder it runs in, not a part of it
        return frozenset(p for p in _positional(argv) if runner_topic(argv) == "build" or p not in (".", "./"))
    return picked


def _narrower(argv: tuple[str, ...], configured: tuple[str, ...] | None) -> bool | None:
    """Whether argv picks part of what configured (or a full run) runs; None when either has no grammar."""
    run = _selection(argv)
    base = _selection(configured) if configured is not None else frozenset()
    return None if run is None or base is None else bool(run - base)


def _narrowed(argv: tuple[str, ...], target: _Target) -> bool | None:
    """None when argv does not run the target; else whether it runs only part of the configured command's tests."""
    step = target.step
    if step is not None and argv[:len(step.argv)] == step.argv:
        found = _narrower(argv, step.argv)
        if found is not None:
            return found
        if runner_topic(argv) == "test":
            return bool(_loose(argv) - _loose(step.argv))
        return any(not arg.startswith("-") for arg in argv[len(step.argv):])
    if target.topic is None or runner_topic(argv) != target.topic:
        return None
    found = _narrower(argv, step.argv if step is not None and runner_topic(step.argv) else None)
    if found is not None:
        return found
    if runner_topic(argv) == "test":
        return bool(_loose(argv) - (_loose(step.argv) if step is not None and runner_topic(step.argv) else frozenset()))
    if step is None:
        return _selects(argv)  # with no configured command only a file or a test id narrows
    return not _positional(argv) <= (_positional(step.argv) if runner_topic(step.argv) else set())
