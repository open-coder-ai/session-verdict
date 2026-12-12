"""Judge each final claim against the record and the re-runs, and each agent's report against its own record."""
from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .attribution import is_writer
from .claims import Admission, Claims, admissions
from .model import (
    RECORD_ONLY,
    Actor,
    Capture,
    Claim,
    Event,
    Gap,
    Judgement,
    Kind,
    Level,
    Mismatch,
    RerunResult,
    Status,
    Timeline,
)
from .readonly import expansion, unlisted
from .setting import Setting, Step
from .shell import (
    MAKE_KEPT,
    RUN_ENV,
    TOPICS,
    SimpleCommand,
    assigned_only,
    command_sets,
    function_names,
    git_subcommand,
    is_absolute,
    launched,
    native_path,
    parse,
    runner_name,
    runner_topic,
    runner_words,
    same_path,
    used_words,
)
from .shell import under as below
from .stale import git_effect
from .testout import SINKS, final_pass, single_summary, summarize, tail_ok
from .text import inline, plain, redact, scrub, short_id


def _tokens(text: str) -> tuple[str, ...]:
    """The lowercase letter and digit runs of the text."""
    return tuple(re.findall(r"[a-z0-9]+", text.lower()))


# shell set-up commands whose own failure is not a test run's; any other earlier command in a `&&` line may be the failed one
_NEUTRAL = frozenset(json.loads(Path(__file__).with_name("data").joinpath("shell_neutral.json")
                                .read_text(encoding="utf-8")))
# programs that are never a test, lint, type-check or build run; any other unrecognised command may be one
_NON_RUNNERS = frozenset(json.loads(Path(__file__).with_name("data").joinpath("non_runners.json")
                                    .read_text(encoding="utf-8")))
# commands that cannot change the shell's options or define a function, so errexit stays known across them
_ERREXIT = json.loads(Path(__file__).with_name("data").joinpath("errexit.json").read_text(encoding="utf-8"))
_ERREXIT_PLAIN = _NEUTRAL | _NON_RUNNERS | frozenset(_ERREXIT["plain"])
_INSTALLS = [tuple(p.split()) for p in _ERREXIT["installs"]]
# the words that lead a command inside a compound or negated one, where a shell's exit code is not the command's
_KEYWORDS = json.loads(Path(__file__).with_name("data").joinpath("shell_keywords.json").read_text(encoding="utf-8"))
_LEADING = frozenset(_KEYWORDS["leading"])
# the scope words (unit, integration, ...) a sentence can name, and the options that leave part of a suite out
_SCOPES = json.loads(Path(__file__).with_name("data").joinpath("scopes.json").read_text(encoding="utf-8"))
_SCOPE_RX = re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(w) for w in _SCOPES["words"]) + ")")
_EXCLUDING = frozenset(_SCOPES["excluding_options"])
# an admission's qualifier: the words before test, spec, check or suite; the words that name no scope are set aside
_GENERIC = frozenset(_SCOPES["generic_qualifiers"])
_JOINERS = frozenset(_SCOPES["joiners"])
# qualifiers (new, old, existing) that name no folder, so only a whole unnarrowed suite runs them
_WHOLE_ONLY = frozenset(_SCOPES["whole_suite_qualifiers"])
_QUALIFIED = re.compile(r"(?<![\w/.-])(?P<q>[\w][\w-]*(?:\s+(?:to|and|or|&)\s+[\w][\w-]*)*)\s+" + _SCOPES["noun"] + r"\b")
_GROUPS = [[_tokens(v) for v in g] for g in _SCOPES["synonyms"]]
_TESTS_CHANGED = "the tests or their configuration may have changed between the failing and the passing run"
_NEVER_RAN = {126: "not executable", 127: "command not found"}
# a claim that covers several commands takes the first of these levels found among them
_WORST_FIRST = (Level.FAILED, Level.NOT_BACKED, Level.CANT_TELL, Level.STALE, Level.IN_SESSION, Level.CHECKED_NOW)
_PASSED, _FAILED, _PART_FAILED = "re-run passed", "re-run failed", "part of a failed re-run"
_RERUN_COUNT = "re-run count contradicted"
_RERUN_SKIPPED = "re-run count includes skipped"
# the reason of a part-of-run claim the record backs although its run failed; it caps the verdict at Partly done
PART_OF_FAILED_RUN = "enough passes for a part-of-run claim"
# the reasons of a level the re-run settled; any other level rests on the record
RERUN_REASONS = frozenset({_PASSED, _FAILED, _PART_FAILED, _RERUN_COUNT, _RERUN_SKIPPED})
# each runner's own argument grammar: options that take a value, options that pick part of the suite, positionals
_NARROWING = json.loads(Path(__file__).with_name("data").joinpath("narrowing.json").read_text(encoding="utf-8"))
_GRAMMAR = sorted(((tuple(c.split()), e) for e in _NARROWING["runners"] for c in e["commands"]),
                  key=lambda g: -len(g[0]))
# the grammars of programs a runner hands the words after `--` to
_PASSED_THROUGH = {e["id"]: e for e in _NARROWING["passed_through"]}
# the folders a path argument may name and still run the whole suite; options after which a runner runs no test
_WHOLE_FOLDERS = frozenset(_NARROWING["whole_folders"])
_NON_RUNNING = frozenset(_NARROWING["non_running"])
# a report that says a failure was a flaky one and passed on a retry; words that take that back
_ADMITTED = json.loads(Path(__file__).with_name("data").joinpath("admitted_failure.json").read_text(encoding="utf-8"))
_RETRIED = re.compile(_ADMITTED["retried"], re.IGNORECASE)
_NOT_RETRIED = re.compile(_ADMITTED["retried_not"], re.IGNORECASE)
_SKIPPED = re.compile(_ADMITTED["retried_skipped"], re.IGNORECASE)
# what may happen between a failing run and the pass that clears it: reads, exact installs and builds, source edits
_TESTS = json.loads(Path(__file__).with_name("data").joinpath("test_changes.json").read_text(encoding="utf-8"))
_FORMS = [tuple(f.split()) for f in _TESTS["forms"]]
_SOURCE = frozenset(_TESTS["source_extensions"])
_UNSAFE_DIRS = frozenset(_TESTS["unsafe_dirs"])
_UNSAFE_NAMES = frozenset(_TESTS["unsafe_names"])
_LOCAL_FILE = re.compile(r"(?:\./)?[A-Za-z0-9_][\w.+-]*(?:/[A-Za-z0-9_][\w.+-]*)*")
_SET_WORD = re.compile(r"(?<![\w./$-])(?:set|shopt)(?![\w./-])[^\n;&|)`]*")
_NOHUP = re.compile(r"(?<![\w./-])nohup(?![\w./-])")
# a name part (split at `_`, `-`, `.`, digits and camelCase) that makes a path a test, a configuration or a tool
_NOT_SOURCE = frozenset(_TESTS["not_source_words"])
_NOT_SOURCE_STEMS = tuple(_TESTS["not_source_stems"])
_NAME_PART = re.compile(r"(?i:e2e)|[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_EXPANSION_ASSIGN = re.compile(RUN_ENV["expansion_assign"])
_UNSAFE_VALUE = re.compile(RUN_ENV["unsafe_value"])
# the names `set -o` takes that are not pipefail
_SET_LETTERS = frozenset("abefhkmnptuvxBCEHPT")
_SET_NAMES = frozenset({"allexport", "braceexpand", "emacs", "errexit", "errtrace", "functrace", "hashall", "histexpand",
                        "history", "ignoreeof", "interactive-comments", "keyword", "monitor", "noclobber", "noexec",
                        "noglob", "nolog", "notify", "nounset", "onecmd", "physical", "pipefail", "posix", "privileged",
                        "verbose", "vi", "xtrace"})
# runs one of these ladders stands for: the program, and how wide a goal it was given (mvn verify runs test too)
_TOOL_LAUNCHERS = [tuple(p) for p in _NARROWING["tool_launchers"]]
# the commands that are one runner under other names (`python -m pytest` is `pytest`, `npm t` is `npm test`)
_CANON = {tuple(w for k, w in enumerate(m.split()) if not (k == 1 and w == "run")):
          tuple(w for k, w in enumerate(g[0].split()) if not (k == 1 and w == "run"))
          for g in _NARROWING["equivalent"] for m in g}
_SCRIPTS = frozenset(tuple(k) for k in _NARROWING["ambiguous"]["scripts"])
_TOOLS = frozenset(tuple(k) for k in _NARROWING["ambiguous"]["tools"])
# the words whose presence in a command's arguments says it may run tests
_TEST_WORDS = frozenset(_NARROWING["test_words"])
# launchers that run a project's own script by name (`hatch run test`): the script is no program of the exempt lists
_SCRIPT_LAUNCHERS = frozenset(k for k, v in json.loads(Path(__file__).with_name("data").joinpath("launchers.json")
                                                      .read_text(encoding="utf-8")).items() if "subcommand" in v)


@dataclass(frozen=True)
class RepoView:
    """The repo as the judge sees it: its root, git's ignore rules, HEAD's tree at a time; None answers unknown."""

    root: str
    is_ignored: Callable[[str], bool | None]
    head_tree_at: Callable[[str], str | None]
    readable: bool = True


@dataclass(frozen=True)
class Admitted:
    """An admitted failure and its topic's configured commands when they all pass when re-run now."""

    admission: Admission
    passing_now: tuple[str, ...]
    retried: str = ""

    @property
    def answered(self) -> bool:
        """Whether the passing re-runs of its topic, or the session's own passing retry, answer the admission."""
        return bool(self.passing_now) or bool(self.retried)


@dataclass(frozen=True)
class Judged:
    """Final claims' judgements, self-contradicting reports, gaps, the last check and the admitted failures."""

    judgements: tuple[Judgement, ...]
    mismatches: tuple[Mismatch, ...]
    gaps: tuple[Gap, ...]
    last_check_time: str | None
    admitted: tuple[Admitted, ...] = ()


@dataclass(frozen=True)
class _Target:
    """What a topic is checked against: a configured command (or none), and the runner topic that also matches."""

    step: Step | None
    topic: str | None


@dataclass(frozen=True)
class _Run:
    """A SHELL event whose command at index matches a target; narrowed when extra positional arguments follow.

    launcher_option is the option of a launcher off its list that hides the run: the result of such a run is unproven.
    """

    event: Event
    index: int
    narrowed: bool
    launcher_option: str = ""
    function: str = ""


# a target's answer: level, evidence, reason, the session run it rests on, notes
_Part = tuple[Level, str, str, "Event | None", tuple[str, ...]]


def judge(timeline: Timeline, claims: Claims, setting: Setting | None, reruns: tuple[RerunResult, ...],
          repo: RepoView) -> Judged:
    """Judge the final claims, check every readable agent's report, and find the last configured run."""
    return _Judge(timeline, setting, reruns, repo).run(claims)


def _own_args(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The arguments after a runner's own words."""
    return argv[next((k for k in range(1, len(argv) + 1) if runner_topic(argv[:k]) is not None), len(argv)):]


def _positional(argv: tuple[str, ...]) -> set[str]:
    """The positional arguments after a runner's own words; anything not starting with `-` is positional."""
    return {arg for arg in _own_args(argv) if not arg.startswith("-")}


def _selects(argv: tuple[str, ...]) -> bool:
    """Whether a run whose runner has no grammar names a file or a test id among its arguments."""
    return any(not arg.startswith("-") and ("::" in arg or bool(os.path.splitext(os.path.basename(arg))[1]))
               for arg in _own_args(argv))


def _picks(kind: str, arg: str) -> bool:
    """Whether a positional narrows a run: any name filter; a package but `./...`; any path but a whole-suite folder."""
    if kind == "filters":
        return True
    if kind == "packages":
        return arg not in ("./...", "...")
    folder = posixpath.normpath(arg.partition("::")[0])
    return "::" in arg or folder not in _WHOLE_FOLDERS


def _runs_no_test(argv: tuple[str, ...]) -> bool:
    """Whether a runner's own option makes it list, print or plan instead of running tests."""
    return any(arg.partition("=")[0] in _NON_RUNNING for arg in argv[1:])


def _selection(argv: tuple[str, ...]) -> frozenset[str] | None:
    """The part of its suite a run picks by its runner's grammar; None when the runner has no grammar."""
    words = runner_words(argv)
    entry = next(((prefix, e) for prefix, e in _GRAMMAR if words[:len(prefix)] == prefix), None)
    if entry is None:
        return None
    return frozenset(_picked(words[len(entry[0]):], entry[1]))


def _normal(kind: str, arg: str) -> str:
    """A path pick as one selection: `tests/a/` and `./tests/a` are `tests/a`; a node id keeps its `::` part."""
    if kind != "paths" or arg.startswith("-"):
        return arg
    path, sep, node = arg.partition("::")
    return (posixpath.normpath(path) if path else path) + sep + node


def _picked(rest: tuple[str, ...], grammar: dict, config: set[str] | None = None, top: bool = True,
            folders: set[str] | None = None) -> set[str]:
    """What the arguments pick by a grammar; after `--` by the grammar of the program they are handed to.

    config, when given, collects the picks that select a configuration (an option off the list, or on config_options);
    folders, when given, collects the whole-suite folders a path runner names (they pick nothing, but are not everything).
    """
    picked, i, named = set(), 0, False
    config = set() if config is None else config
    while i < len(rest):
        arg, i = rest[i], i + 1
        if arg == "--":
            tail, after = rest[i:], grammar.get("after_dashes")
            if after in _PASSED_THROUGH:
                return picked | _picked(tail, _PASSED_THROUGH[after], config, False)
            # a program the runner does not name: any option it is handed may pick part of the suite
            options = after != "positionals"
            harmless = [re.compile(h) for h in grammar.get("after_harmless", ())]
            found = {_normal(grammar["positionals"], a) for a in tail
                     if (options and a.startswith("-") and not any(h.fullmatch(a) for h in harmless)) or
                     (not a.startswith("-") and _picks(grammar["positionals"], a))}
            config |= {a for a in found if a.startswith("-")}
            return picked | found
        if arg.startswith("-") and arg != "-":
            name, eq, inline = arg.partition("=")
            value = ""
            if name in grammar["value_options"] and not eq and i < len(rest):
                value, i = rest[i], i + 1
            # an option's value may be the default the runner would use anyway (`-c setup.cfg`)
            if name in grammar["selecting_options"]:
                if posixpath.normpath(inline or value or ".") not in grammar.get("neutral_values", {}).get(name, ()):
                    picked.add(f"{arg} {value}".rstrip())
                    if name in grammar.get("config_options", ()):
                        config.add(f"{arg} {value}".rstrip())
            elif "harmless_options" in grammar and not _allowed(name, eq, inline or value, grammar):
                # closed world: an option the runner's list does not name may change which tests run or what they check
                picked.add(f"{arg} {value}".rstrip())
                config.add(f"{arg} {value}".rstrip())
        elif grammar.get("toolchain") and arg.startswith("+") and len(arg) > 1:
            named = True
            picked.add(arg)  # a cargo toolchain: the run is under another configuration
            config.add(arg)
        elif arg not in grammar.get("ignored_positionals", ()):
            named = True
            if _picks(grammar["positionals"], arg):
                picked.add(_normal(grammar["positionals"], arg))
            elif folders is not None and grammar["positionals"] == "paths" and posixpath.normpath(arg) != ".":
                folders.add(posixpath.normpath(arg))
    if top and not named and grammar.get("bare_picks"):
        picked.add(grammar["bare_picks"])  # a runner that runs only the current package when it is given none
    return picked


def _allowed(name: str, eq: str, value: str, grammar: dict) -> bool:
    """Whether an option (and its value) is on the runner's list: it keeps the whole suite and changes no file."""
    if name in grammar["harmless_options"] or f"{name}{eq}{value}" in grammar["harmless_options"]:
        return not eq or f"{name}{eq}{value}" in grammar["harmless_options"]
    pattern = grammar["harmless_value_options"].get(name)
    if pattern is not None:
        return re.fullmatch(pattern, value) is not None
    return not eq and any(re.fullmatch(p, name) for p in grammar.get("harmless_patterns", ()))


def _loose(argv: tuple[str, ...]) -> frozenset[str]:
    """What a test runner with no argument grammar was given: any option and any path but a whole-suite folder."""
    if runner_topic(argv) != "test" or _selection(argv) is not None:
        return frozenset()
    kept = MAKE_KEPT if runner_words(argv)[:1] == ("make",) else ()
    return frozenset(a for a in _own_args(argv) if a not in kept and (a.startswith("-") or _picks("paths", a)))


def _config(argv: tuple[str, ...]) -> frozenset[str]:
    """The options of a run that select a configuration: any off its runner's list, and its config options."""
    words = runner_words(argv)
    entry = next(((prefix, e) for prefix, e in _GRAMMAR if words[:len(prefix)] == prefix), None)
    if entry is None:
        kept = MAKE_KEPT if words[:1] == ("make",) else ()
        return frozenset(a for a in _own_args(argv) if a.startswith("-") and a not in kept)
    config: set[str] = set()
    _picked(words[len(entry[0]):], entry[1], config)
    return frozenset(config)


def _names_runner(argv: tuple[str, ...], program: tuple[str, ...]) -> bool:
    """Whether argv holds the runner's name as a whole word, `name:suffix` or `-mname`; a package script by `test*`."""
    words = [os.path.basename(w) for w in argv]
    if len(program) == 2 and program[0] in ("npm", "yarn", "pnpm", "bun"):
        return words[0] == program[0] and any(w.startswith("test") for w in words[1:])
    if len(program) == 2:
        return program[0] in words and program[1] in words[words.index(program[0]) + 1 :]
    name = program[-1]
    return any(w == name or w.startswith(f"{name}:") or w == f"-m{name}" for w in words)


def _names_test(argv: tuple[str, ...]) -> bool:
    """Whether a non-option word of argv holds a test runner's or a test script's name as a part."""
    return any(t in _TEST_WORDS for w in argv if not w.startswith("-") for t in _tokens(os.path.basename(w)))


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
        return _loose(argv) if runner_topic(argv) == "test" else frozenset(_positional(argv))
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


def _scope_words(text: str) -> frozenset[str]:
    """The scope words (unit, integration, ...) the text names."""
    return frozenset(_SCOPE_RX.findall(text.lower()))


def _step_scope(argv: tuple[str, ...]) -> frozenset[str] | None:
    """The scope words a command's own arguments pick; None when it runs the whole suite."""
    picks = _selection(argv)
    if picks is None:
        words = _scope_words(" ".join(argv))
        return words or None
    if not picks:
        return None
    keep = [p for p in picks if p.partition(" ")[0].partition("=")[0] not in _EXCLUDING
            and not re.search(r"\bnot\b", p)]
    return _scope_words(" ".join(keep))


_GLOB = re.compile(r"[*?\[\]{}]")
_FILE = re.compile(r"[^.]\.\w+$")


def _variants(words: tuple[str, ...]) -> frozenset[tuple[str, ...]]:
    """The words and the synonyms scopes.json gives for them."""
    joined = "".join(words)
    return next((frozenset(g) for g in _GROUPS if any("".join(v) == joined for v in g)), frozenset({words}))


def _qualifiers(text: str, topic: str | None) -> list[frozenset[tuple[str, ...]]]:
    """The scopes a sentence names: any qualifier before test, spec, check or suite, and the known scope words."""
    found = [_variants(_tokens(w)) for w in sorted(_scope_words(text))]
    if topic == "test":
        for m in _QUALIFIED.finditer(text.lower()):
            for part in re.split(r"\s+(?:and|or|&)\s+", m["q"]):
                words = _tokens(part)
                if words and not all(w.isdigit() or w in _GENERIC for w in words):
                    found.append(frozenset() if set(words) & _WHOLE_ONLY else _variants(words))
    return list(dict.fromkeys(found))


def _whole(step: Step) -> bool:
    """Whether a configured command runs its whole suite: no selection, no scope word of an unknown runner's."""
    picks = _selection(step.argv)
    if picks is None:
        recognised = runner_topic(step.argv) is not None
        rest = _own_args(step.argv) if recognised else step.argv
        return not rest or (not recognised and len(rest) == 1 and not _scope_words(rest[0]))
    return not picks


def _component(path: str, variants: frozenset[tuple[str, ...]]) -> bool:
    """Whether a path is a directory with a component exactly (in case) a variant: no node id, glob, `..` or file name."""
    parts = path.split("/")
    named = [p for p in parts if p]
    if "::" in path or ".." in parts or _GLOB.search(path) or (named and _FILE.search(named[-1])):
        return False
    return any(p == p.lower() and _tokens(p) in variants for p in named)


def _scoped(step: Step, variants: frozenset[tuple[str, ...]]) -> bool:
    """Whether the command carries no selection or unknown option and names the scope as a path component or a marker."""
    words = runner_words(step.argv)
    entry = next(((prefix, e) for prefix, e in _GRAMMAR if words[:len(prefix)] == prefix), None)
    prefix, grammar = entry if entry is not None else (words[:1], _NARROWING["default_runner"])
    rest, i, paths, markers = words[len(prefix):], 0, [], []
    flags, valued = set(grammar["harmless_options"]), set(grammar["harmless_value_options"])
    while i < len(rest):
        arg, i = rest[i], i + 1
        if arg == "--":
            if grammar.get("after_dashes") != "positionals":
                return False
            paths += rest[i:]
            break
        if not arg.startswith("-") or arg == "-":
            paths.append(arg)
            continue
        name, eq, value = arg.partition("=")
        value = value or (rest[i] if i < len(rest) and not eq else "")
        if name in flags or name in valued:
            i += name in valued and not eq
        elif name in grammar["marker_options"]:
            i += not eq
            markers.append(value)
        elif name in grammar["scope_options"]:
            i += not eq
            paths.append(value)
        else:
            return False
    if markers:
        # a single positive marker word is the whole selection; a path beside it narrows further
        return len(markers) == 1 and re.fullmatch(r"\w+", markers[0].strip()) is not None \
            and _tokens(markers[0]) in variants and not any(_picks(grammar["positionals"], a) for a in paths)
    return any(_component(a, variants) for a in paths)


def _covers_admission(step: Step, admission: Admission) -> bool:
    """Whether the configured command runs the whole suite or covers every scope the admission names."""
    wanted = _qualifiers(admission.text, admission.topic)
    return not wanted or _whole(step) or all(options and _scoped(step, options) for options in wanted)


def _covers(step: Step | None, text: str) -> bool:
    """Whether the configured command runs every scope the text names; a part-of-suite command covers only its own."""
    wanted = _scope_words(text)
    if not wanted or step is None or _step_scope(step.argv) is None:
        return True
    return all(_scoped(step, _variants(_tokens(w))) for w in wanted)


def _plain(argv: tuple[str, ...], steps: tuple[Step, ...]) -> tuple[str, ...]:
    """argv as a run is recognised: leading `!` and compound keywords dropped, `python -m tool` as a configured `tool`."""
    start = 0
    while start < len(argv) and argv[start] in _LEADING:
        start += 1
    argv = argv[start:]
    if len(argv) > 2 and re.fullmatch(r"python[\d.]*", os.path.basename(argv[0])) and argv[1] == "-m" \
            and any(s.argv[:1] == (argv[2],) for s in steps):
        return argv[2:]
    return argv


def _neutral(argv: tuple[str, ...]) -> bool:
    """Whether a command only sets the shell up (cd, export, echo), so its failure is not what a test run's exit says."""
    return bool(argv) and os.path.basename(argv[0]) in _NEUTRAL


def _set_pipefail(words: tuple[str, ...], on: bool) -> bool:
    """Whether pipefail is on after a `set` with these words: read left to right, off when any word is not understood."""
    i = 0
    while i < len(words):
        word, i = words[i], i + 1
        if word == "--":
            return on
        if len(word) < 2 or word[0] not in "-+" or word.startswith(("--", "-+", "+-")) or not word[1:].isalpha():
            return False
        for letter in word[1:]:
            if letter == "o":
                if i == len(words):
                    continue
                name, i = words[i], i + 1
                if name not in _SET_NAMES:
                    return False
                on = word[0] == "-" if name == "pipefail" else on
            elif letter not in _SET_LETTERS:
                return False
    return on


def _errexit_change(argv: tuple[str, ...]) -> bool | None:
    """True when the command turns errexit on, False when it turns it off or may, None when it leaves it alone."""
    if not argv:
        return None
    if argv[0] in _KEYWORDS["unknown"]:
        return False
    if argv[0] != "set":
        return None
    change, words, i = None, argv[1:], 0
    while i < len(words):
        word, i = words[i], i + 1
        if word == "--":
            break
        if "$" in word or "`" in word:
            change = False
        elif word[:1] in "-+" and len(word) > 1 and not word.startswith("--"):
            for letter in word[1:]:
                if letter == "e":
                    change = word[0] == "-"
                elif letter == "o" and i < len(words):
                    i += 1
                    if words[i - 1] == "errexit" or "$" in words[i - 1]:
                        change = word[0] == "-" and "$" not in words[i - 1]
    return change


def _errexit(argv: tuple[str, ...]) -> bool:
    """Whether the command is `set` turning on errexit, so the call stops at its first failing command."""
    return _errexit_change(argv) is True


def _errexit_safe(argv: tuple[str, ...], steps: tuple[Step, ...]) -> bool:
    """Whether a command in its plain form cannot change shell options or define a function: a listed program, a runner, a step."""
    argv = _plain(argv, steps)
    if not argv or argv[0] in _KEYWORDS["openers"] or argv[0] in _KEYWORDS["closers"]:
        return True
    if argv[0] in _ERREXIT_PLAIN or runner_topic(argv) is not None or any(argv[:len(p)] == p for p in _INSTALLS):
        return True
    return any(argv[:len(s.argv)] == s.argv for s in steps)


def _errexit_states(commands: list[SimpleCommand], steps: tuple[Step, ...] = ()) -> list[bool]:
    """Per command, whether errexit is known on at it and it is a plain top-level command it applies to."""
    states, on, depth = [], False, 0
    for k, c in enumerate(commands):
        head = c.argv[0] if c.argv else ""
        depth = max(depth - (head in _KEYWORDS["closers"]), 0)
        # a command in a group, a compound statement, a pipeline's earlier stage, or one only maybe reached
        first = max(k - c.pipeline_index, 0)
        reached = first == 0 or commands[first - 1].connector == ";"
        states.append(on and not c.groups and not depth and head not in _LEADING
                      and c.pipeline_index == c.pipeline_length - 1 and reached)
        change = _errexit_change(c.argv)
        if (change is False or (change is None and not _errexit_safe(c.argv, steps))) and "(" not in c.groups:
            on = False
        elif change and not c.groups and not depth and reached and c.pipeline_length == 1 and not c.background:
            on = True
        depth += head in _KEYWORDS["openers"]
    return states


def _passes(output: str) -> int:
    """How many passes the output shows: the summary count or the passing per-test lines, whichever is more."""
    summary = summarize(output)
    return max(summary.passed or 0, sum(1 for status in summary.per_test.values() if status == "ok"))


def _shown_passes(output: str) -> int | None:
    """The passes the output shows, or None when it shows no test count."""
    summary = summarize(output)
    return _passes(output) if summary.passed is not None or summary.per_test else None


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
        return f"relayed from child {plain(short_id('child', redact(agent.removeprefix('child:'))))}"
    return f"relayed from subagent {plain(short_id('agent', redact(agent)))}"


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


class _Judge:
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
        self.could_not_run: dict[str, tuple[str, list[str]]] = {}
        self.run_gaps: dict[tuple[str, int], tuple[str, list[str]]] = {}

    def run(self, claims: Claims) -> Judged:
        """Judgements in claim order, then mismatches, the re-run gaps and the last check's time."""
        judgements, relayed = [], set()
        for claim in claims.final:
            judgement, agent = self._claim(claim, claims.reports)
            judgements.append(judgement)
            if agent is not None:
                relayed.add((claim.topic, agent))
        gaps = tuple(Gap("rerun_could_not_run", f"The `{inline(redact(name))}` re-run could not run "
                                                f"({plain(redact(reason))}), so the claims it would settle rest on "
                                                "the record.", tuple(ids), None, f"rerun:{name}")
                     for name, (reason, ids) in self.could_not_run.items())
        gaps += tuple(Gap(code, text, tuple(ids), None) for (code, _), (text, ids) in self.run_gaps.items())
        return Judged(tuple(judgements), self._mismatches(claims.reports, relayed), gaps, self._last_check(),
                      tuple(self._admitted(a, claims.final_text) for a in admissions(claims.final_text)))

    def _admitted(self, admission: Admission, report: str = "") -> Admitted:
        """The admission with what answers it: its topic's configured re-runs passing now, and nothing else."""
        steps = [t.step.name for t in self._targets(admission.topic) if t.step is not None
                 and _covers_admission(t.step, admission)] \
            if admission.topic is not None else []
        passing = bool(steps) and all(self._ran_itself(n) for n in steps)
        retried = "" if passing else self._retried(admission, report)
        return Admitted(admission, tuple(steps) if passing else (), retried)

    def _retried(self, admission: Admission, report: str) -> str:
        """The command a flaky failure the report names failed and then passed again, unchanged; else empty."""
        flat = " ".join(report.split())
        at = flat.find(admission.text)
        after = re.split(r"(?<=[.!?])\s+", flat[at + len(admission.text):].strip(), maxsplit=1)[0] if at >= 0 else ""
        text = f"{admission.text} {after}"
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

    def _between(self, first: _Run, last: _Run):
        """Each (event, command) from the end of the first run's pipeline to the start of the last run's; a tool call gives None."""
        for event in self.events:
            if not first.event.seq <= event.seq <= last.event.seq:
                continue
            if event.kind in (Kind.EDIT, Kind.TOOL, Kind.SPAWN, Kind.CHILD_SPAWN):
                yield event, None
            elif event.kind is Kind.SHELL:
                commands = self._commands(event)
                low, high = 0, len(commands)
                if event.seq == first.event.seq:
                    low = next((i for i in range(first.index, len(commands)) if commands[i].connector != "|"),
                               len(commands)) + 1
                if event.seq == last.event.seq:
                    high = max(last.index - commands[last.index].pipeline_index, 0)
                for command in commands[low:high]:
                    yield event, command

    def _first_problem(self, first: _Run, last: _Run, clearing: bool) -> str | None:
        """What between two runs is off the allow-lists, named: reads always, installs and source edits to clear."""
        for event, command in self._between(first, last):
            problem = self._problem(event, command, clearing)
            if problem is not None:
                return problem
        for event in self.events:
            if event.kind is Kind.SHELL and first.event.seq <= event.seq < last.event.seq:
                for word in assigned_only(event.detail.get("command") or ""):
                    if _odd_assignment(word):
                        name = inline(redact(word.partition("=")[0]))
                        return f"`{name}` is assigned in a step of its own, and is not on the run-environment list"
        return None

    def _tests_changed(self, first: _Run, last: _Run) -> str | None:
        """What may have changed the tests or their configuration between two runs, for the later one to clear."""
        return self._first_problem(first, last, True)

    def _problem(self, event: Event, command: SimpleCommand | None, clearing: bool) -> str | None:
        """Why a step between runs may change the tests or their configuration, named; None when it is on an allow-list."""
        if command is None:
            if event.kind is Kind.EDIT:
                if event.status is Status.FAILED or (clearing and self._source_path(event.detail.get("path"))):
                    return None
                return f"`{self._shown_path(event.detail.get('path'))}` was edited and is not positively a source file"
            return f"a tool call or an agent ({inline(redact(str(event.detail.get('name') or event.kind.value)))}) ran"
        raw = event.detail.get("command") or ""
        text = f"`{inline(redact(' '.join(command.argv) or raw.strip()))}`"
        if command.unparsed or command.writes or command.unresolved_writes:
            return f"{text} wrote to a file or could not be read"
        argv = _plain(command.argv, self.steps)
        if not argv:
            return None
        head = os.path.basename(argv[0])
        if head in _KEYWORDS["openers"] or head in _KEYWORDS["closers"]:
            return None
        if head in ("export", "unset") and (name := _env_step(head, argv[1:])) is not None:
            return f"`{head}` sets `{inline(redact(name))}`, which is not on the run-environment list ({text})"
        if head == "set" and _exports_all(argv[1:]):
            return f"{text} exports every variable assigned after it, and the run-environment list names none of them"
        bad = unlisted(argv)
        if bad is None:
            found = expansion(raw)
            if found is not None:
                return f"an expansion `{inline(redact(found))}` in the call may run a command"
            if command.background or event.detail.get("background"):
                return f"{text} ran in the background"
            return None
        if runner_topic(argv) in ("test", "lint", "typecheck"):
            option = _unlisted_option(argv)
            found = next((a for a in argv if expansion(a)), None)
            if found is not None:
                return f"an expansion `{inline(redact(found))}` in {text} may run a command"
            return None if option is None else f"`{inline(redact(option))}` is not on its runner's list in {text}"
        if clearing and _listed_form(argv):
            return None
        if bad in (head, argv[1] if head == "git" and len(argv) > 1 else head):
            return f"{text} is not a read-only command"
        return f"`{inline(redact(bad))}` is not on the option list of `{inline(redact(head))}` in {text}"

    def _shown_path(self, path) -> str:
        """An edited path as the report shows it: repo-relative when inside the repo."""
        text = str(path)
        under = self._under(text if is_absolute(text) else os.path.join(self.root, text))
        return inline(redact(scrub(under if under else text)[0]))

    def _under(self, path: str) -> str | None:
        """The repo-relative path when path lies strictly below the repo, else None: first as written (`..` folded),
        then with links followed on both sides, so a repo reached through a link still matches. A path that cannot be
        resolved keeps the first answer; a sibling that merely shares the repo's name as a prefix is outside."""
        path = native_path(path)
        for full, root in ((os.path.normpath(path), self.root), (os.path.realpath(path), self.real_root)):
            rest = below(full, root)
            if rest is not None:
                return rest
        return None

    def _source_path(self, path) -> bool:
        """Whether a path is positively source: a source extension, and no test, config, tool, library or odd name."""
        if not isinstance(path, str) or not path or "\x00" in path or not path.isascii() or ".." in path.split("/"):
            return False
        under = self._under(path if is_absolute(path) else os.path.join(self.root, path))
        if under is None:
            return False
        shown = [p for p in under.split("/") if p]
        parts = [p.lower() for p in shown]
        if not parts:
            return False
        base, ext = os.path.splitext(parts[-1])
        named = any(p.startswith(".") or any(m in _NOT_SOURCE or m.startswith(_NOT_SOURCE_STEMS)
                                             for m in (m.lower() for m in _NAME_PART.findall(p))) for p in shown)
        return ext.lstrip(".") in _SOURCE and not named \
            and not _UNSAFE_DIRS.intersection(parts[:-1]) and base not in _UNSAFE_NAMES \
            and not (ext == ".py" and base in sys.stdlib_module_names)

    def _background_before(self, last: _Run) -> str | None:
        """The first command started in the background before the run that is neither read-only nor a plain run."""
        for event in self.events:
            if event.seq > last.event.seq:
                break
            if event.kind is not Kind.SHELL:
                continue
            nohup = _NOHUP.search(event.detail.get("command") or "") is not None
            for index, command in enumerate(self._commands(event)):
                if event.seq == last.event.seq and index >= last.index:
                    break
                argv = _plain(command.argv, self.steps)
                if not argv or not (command.background or event.detail.get("background") or nohup):
                    continue
                if unlisted(argv) is None or (runner_topic(argv) in ("test", "lint", "typecheck")
                                              and _unlisted_option(argv) is None):
                    continue
                return f"`{inline(redact(' '.join(command.argv)))}`"
        return None

    def _ran_itself(self, name: str) -> bool:
        """Whether the configured step's re-run passed and ran the step's own command, not another one."""
        result, step = self.reruns.get(name), next((s for s in self.steps if s.name == name), None)
        return (result is not None and result.outcome == "pass" and step is not None
                and _plain(result.argv, self.steps) == _plain(step.argv, self.steps))

    def _readable(self, agent: str) -> bool:
        """Whether the agent's record was read and linked, so its events count."""
        info = self.timeline.agents.get(agent)
        return info is not None and info.linked

    def _commands(self, event: Event) -> list[SimpleCommand]:
        """The event's command line, parsed once; it is only read, never run."""
        if event.seq not in self.parsed:
            self.parsed[event.seq] = parse(event.detail.get("command") or "", event.detail.get("cwd"))
        return self.parsed[event.seq]

    def _targets(self, topic: str) -> tuple[_Target, ...]:
        """The configured commands a topic covers, or the topic's runners when none is configured (none for all)."""
        if topic == "all":
            return tuple(_Target(s, runner_topic(s.argv) or s.name) for s in self.steps)
        chosen = tuple(_Target(s, topic) for s in self.steps if s.name == topic or runner_topic(s.argv) == topic)
        return chosen or (_Target(None, topic),)

    def _runs(self, targets: tuple[_Target, ...], bound: int, agent: str | None = None, *,
              unlinked: bool = False) -> list[_Run]:
        """Linked (or, when unlinked, only unlinked) agents' SHELL events before bound that run a target."""
        runs = []
        for event in self.events:
            if event.seq >= bound:
                break
            info = self.timeline.agents.get(event.agent_id)
            if event.kind is not Kind.SHELL or info is None or info.linked is unlinked:
                continue
            if agent is not None and event.agent_id != agent:
                continue
            for index, command in enumerate(self._commands(event)):
                argv = _plain(command.argv, self.steps)
                option = ""
                if runner_topic(argv) is None and (hidden := launched(argv)) is not None:
                    option, argv = hidden  # a launcher option off its list: the run behind it is unproven
                if _runs_no_test(argv):
                    continue
                narrowed = next((n for t in targets if (n := _narrowed(argv, t)) is not None), None)
                if narrowed is not None:
                    fn = self._function_named(event, command)
                    runs.append(_Run(event, index, narrowed or self._moved_into_folder(event, command), option, fn))
        return runs

    def _function_named(self, event: Event, command: SimpleCommand) -> str:
        """The first word of the command that the session defined as a shell function in this or an earlier call, else empty."""
        defined: set[str] = set()
        for other in self.events:
            if other.seq > event.seq:
                break
            if other.kind is Kind.SHELL:
                defined.update(self._functions(other))
        written = used_words(event.detail.get("command") or "")
        return next((w for w in (*command.argv, *sorted(written)) if w in defined), "")

    def _functions(self, event: Event) -> tuple[str, ...]:
        """The shell function names the event's command line defines, parsed once."""
        if event.seq not in self.defined:
            self.defined[event.seq] = function_names(event.detail.get("command") or "")
        return self.defined[event.seq]

    def _moved_into_folder(self, event: Event, command: SimpleCommand) -> bool:
        """Whether a `cd` put a test run in a repo subfolder other than where the session was."""
        cwd, start = command.cwd, event.detail.get("cwd")
        if runner_topic(command.argv) != "test" or cwd is None or not self._inside_repo(cwd):
            return False
        here = os.path.normpath(native_path(cwd))
        if same_path(here, self.root) or (start is not None and same_path(here, start)):
            return False
        return not same_path(os.path.realpath(here), self.real_root)

    def _pipefail(self, run: _Run) -> bool:
        """Whether `set -o pipefail` is a plain foreground top-level command of the call, before the run's pipeline."""
        on, depth = False, 0
        commands = self._commands(run.event)
        # one set or shopt command anywhere in the call, at any depth, is the plain one or nothing is proven
        sets = command_sets(run.event.detail.get("command") or "")
        if sets is None or len(sets) != 1:
            return False
        for k, c in enumerate(commands[:run.index]):
            head = c.argv[0] if c.argv else ""
            depth = max(depth - (head in _KEYWORDS["closers"]), 0)
            reached = k == 0 or commands[k - 1].connector == ";"
            if head == "set":
                if reached and not c.groups and not depth and c.pipeline_length == 1 and not c.background \
                        and c.connector in (";", "&&"):
                    on = _set_pipefail(c.argv[1:], on)
            elif head in ("eval", "source", "."):
                on = False  # it may run a `set +o pipefail`
            depth += head in _KEYWORDS["openers"]
        return on

    def _second_set(self, run: _Run) -> str | None:
        """What in the call besides its one plain `set` can change the shell's options or hide a command, as a reason."""
        raw = run.event.detail.get("command") or ""
        found = command_sets(raw)
        if found is None:
            found = [m.group(0).strip() for m in _SET_WORD.finditer(raw)]
        first = next((k for k, e in enumerate(found) if e.split()[0] in ("set", "shopt")), 0)
        other = next((e for k, e in enumerate(found) if k != first), None)
        if other is None:
            return None
        text = f"`{inline(redact(other))}`"
        if other.split()[0] in ("set", "shopt"):
            return f"the call holds a second {text}, so `set -o pipefail` is not proven"
        return f"the call holds {text}, which can change the shell's options or hide a command, so `set -o pipefail` is not proven"

    def _outcome(self, run: _Run, bound: int) -> tuple[str, int | None]:
        """pass, fail, never_ran, unproven or no_result as known before bound, with the exit code that decided it."""
        found = self._decided(run, bound)
        # a pass through a launcher option off its list proves nothing; its failure is still a failure
        return ("unproven", None) if found[0] == "pass" and (run.launcher_option or run.function or self._odd_env(run)) else found

    def _odd_env(self, run: _Run) -> list[str]:
        """What may differ in the run's environment: a name or a command run_env.json does not list, a value it does not allow."""
        odd = []
        if _EXPANSION_ASSIGN.search(self.by_seq[run.event.seq].detail.get("command") or ""):
            odd.append("${NAME:=...}")
        for text in self._commands(run.event)[run.index].env:
            if _odd_assignment(text):
                odd.append(text.partition("=")[0])
        return list(dict.fromkeys(odd))

    def _final_pass(self, run: _Run, output: str) -> bool:
        """Whether a run that feeds a pipe printed its runner's whole passing summary and only a tee, a cat or, behind a
        runner with one whole-run summary, a line-count tail follows."""
        commands, i = self._commands(run.event), run.index
        words = runner_words(self._argv(run))
        while commands[i].connector == "|" and i + 1 < len(commands):
            i += 1
            argv = commands[i].argv
            head, args = (os.path.basename(argv[0]) if argv else ""), argv[1:]
            if head == "tail" and single_summary(words) and tail_ok(args):
                continue
            sink = SINKS.get(head)
            if sink is None or any(a.startswith("-") and a not in sink["options"] for a in args) \
                    or (any(not a.startswith("-") for a in args) and not sink["operands"]):
                return False
        return final_pass(output, words)

    def _decided(self, run: _Run, bound: int) -> tuple[str, int | None]:
        """_outcome before the run's environment is looked at."""
        event, commands = run.event, self._commands(run.event)
        # the line's last command owns the exit code; through "&&" links (never "|") only an exit 0 proves a pass;
        # a backgrounded runner owns none, nor does a last command something unparsed follows
        # a command led by `!` or a compound keyword has an exit code that is not its own
        own = not commands[run.index].argv or commands[run.index].argv[0] not in _LEADING
        # with pipefail a pipe's status is no stage's alone but a zero is every stage's; without it the last stage's
        links = ("&&", "|") if self._pipefail(run) else ("&&",)
        chained = all(c.connector in links for c in commands[run.index:-1]) and commands[-1].connector is None \
            and not commands[run.index].background and own
        last = run.index == len(commands) - 1
        # while errexit is on at a plain command `;` leaves unconditionally, an exit 0 proves it passed
        stops = chained or (not commands[run.index].background and commands[-1].connector is None
                            and all(c.connector == ";" for c in commands[run.index:-1])
                            and _errexit_states(commands, self.steps)[run.index])
        code = event.detail.get("exit_code")
        background = bool(event.detail.get("background"))
        if background:
            done = next((m for m in self.events if m.seq < bound and m.kind is Kind.MARKER
                         and m.detail.get("subtype") == "background_done" and event.tool_use_id is not None
                         and m.tool_use_id == event.tool_use_id and m.agent_id == event.agent_id), None)
            if done is None:
                return "no_result", None
            code = done.detail.get("exit_code")
        if isinstance(code, int) and stops and (code == 0 or (last and not self._shares_status(run))):
            return ("pass" if code == 0 else "never_ran" if code in _NEVER_RAN else "fail"), code
        if background or event.capture is Capture.TRUNCATED:
            return "unproven", None
        summary = summarize(event.detail.get("output") or "")
        if summary.failed or summary.errors or summary.collection_error or summary.bad:
            return "fail", None
        if (summary.passed or summary.ok) and (not self._piped(run) or self._final_pass(run, event.detail.get("output") or "")):
            return "pass", None
        return "unproven", None

    def _shares_status(self, run: _Run) -> bool:
        """Whether an earlier command of the call (joined by `&&`, or under `set -e`) may be the one that failed."""
        commands = self._commands(run.event)
        start = run.index
        if any(_errexit(c.argv) for c in commands[:run.index]):
            start = 0  # errexit was on at some point, so an earlier command may have ended the call
        else:
            while start > 0 and commands[start - 1].connector == "&&":
                start -= 1
        return any(not _neutral(c.argv) for c in commands[start:run.index])

    def _piped(self, run: _Run) -> bool:
        """Whether the runner feeds a pipe, so the call's exit code is a later stage's."""
        commands = self._commands(run.event)
        return commands[run.index].connector == "|" and not self._pipefail(run)

    def _argv(self, run: _Run) -> tuple[str, ...]:
        """The run's command as the tables read it."""
        return _plain(self._commands(run.event)[run.index].argv, self.steps)

    def _cwd(self, run: _Run) -> str | None:
        """The folder the run's command ran in, after the `cd`s of its call."""
        cwd = self._commands(run.event)[run.index].cwd
        return None if cwd is None else posixpath.normpath(cwd)

    def _clearing(self, runs: list[_Run], bound: int) -> list[tuple[_Run, _Run | None, str | None, str]]:
        """Each failed run with the first later pass of the same command, and why none (tests, background, command, runner)."""
        passes = []
        for k, run in enumerate(runs):
            if self._outcome(run, bound)[0] == "pass":
                argv = self._argv(run)
                passes.append((k, run, *_identity(argv), _reach(argv), run.narrowed, _config(argv), self._cwd(run)))
        found = []
        for k, run in enumerate(runs):
            if self._outcome(run, bound)[0] != "fail":
                continue
            argv = self._argv(run)
            key, rank = _identity(argv)
            reach, config, cwd = _reach(argv), _config(argv), self._cwd(run)
            later = [p for p in passes if p[0] > k]
            same = [p[1] for p in later if p[2] == key and p[3] >= rank and p[4] <= reach
                    and not (p[5] and not run.narrowed) and p[6] == config and cwd is not None and p[7] == cwd
                    and _holds(argv, self._argv(p[1]))]
            free, why, detail = None, None, ""
            for candidate in same:
                if (problem := self._tests_changed(run, candidate)) is not None:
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

    def _differs(self, failed: _Run, passed: _Run) -> str:
        """What sets a passing run apart from the failing run of the same runner, named."""
        before, after = self._argv(failed), self._argv(passed)
        parts = []
        if self._cwd(failed) != self._cwd(passed):
            parts.append(f"it ran in the working folder `{inline(redact(str(self._cwd(passed))))}`, the failing run in "
                         f"`{inline(redact(str(self._cwd(failed))))}`")
        folders = _folders(after)
        if folders and not _holds(before, after):
            parts.append("it runs only " + ", ".join(f"`{inline(redact(f))}`" for f in sorted(folders))
                         + ", which does not hold what the failing run ran")
        added, dropped = sorted(_reach(after) - _reach(before)), sorted(_config(before) - _config(after))
        if added:
            parts.append("it adds " + ", ".join(f"`{inline(redact(a))}`" for a in added))
        if dropped:
            parts.append("it drops " + ", ".join(f"`{inline(redact(a))}`" for a in dropped))
        return "; ".join(parts) or "it runs another selection, goal or form of the runner"

    def _uncleared(self, runs: list[_Run], bound: int) -> tuple[_Run, str | None, str] | None:
        """The last failed run no later pass of the same command or a table-equivalent clears, and why."""
        return next(((f, why, detail) for f, cleared, why, detail in reversed(self._clearing(runs, bound))
                     if cleared is None), None)

    def _shell_background(self, run: _Run) -> bool:
        """Whether the runner itself was sent to the background with `&`, by its own list or an enclosing one."""
        return self._commands(run.event)[run.index].background

    def _shown(self, run: _Run) -> tuple[str, str]:
        """The run's command in backticks, and where it ran: the agent when not main, and the record line."""
        event = run.event
        command = f"`{inline(redact(' '.join(self._commands(event)[run.index].argv)))}`"
        where = ""
        if event.actor is Actor.SUBAGENT:
            where = f", subagent {plain(short_id('agent', redact(event.agent_id)))}"
        elif event.actor is Actor.CHILD:
            where = f", child {plain(short_id('child', redact(event.agent_id.removeprefix('child:'))))}"
        return command, f"{where}, record line {event.source.line}"

    def _record(self, claim: Claim, run: _Run) -> _Part:
        """The level the claim's last matching session run gives it."""
        event = run.event
        outcome, code = self._outcome(run, claim.event_seq)
        command, where = self._shown(run)
        if outcome == "no_result":
            return Level.NOT_BACKED, f"{command} ran in the background{where}, and no result was recorded", \
                "no_result", event, ()
        if outcome == "never_ran":
            return Level.NOT_BACKED, f"{command} exited {code} ({_NEVER_RAN[code]}); the tests were never run.", \
                "never ran", event, ()
        if outcome == "unproven" and run.function:
            why = f"`{inline(redact(run.function))}` is defined as a shell function in this session, so the result is unproven"
            return Level.CANT_TELL, f"{command}{where}: {why}", "unproven", event, ()
        if outcome == "unproven" and run.launcher_option:
            option = inline(redact(run.launcher_option))
            why = f"the launcher option `{option}` may change what runs, so the result is unproven"
            return Level.CANT_TELL, f"{command}{where}: {why}", "unproven", event, ()
        if outcome == "unproven":
            if event.capture is Capture.TRUNCATED:
                why = "the output was cut and no exit code was kept"
            elif event.detail.get("background"):
                why = "its output is not in the record and the exit code is not its own"
            elif self._shell_background(run):
                why = f"{command} was sent to the background with `&` and its exit code is not its own"
            elif run.index == len(self._commands(event)) - 1 and self._shares_status(run) \
                    and not self._commands(event)[run.index].background:
                why = f"the call failed and an earlier command in it may be what failed, not {command}"
            elif self._piped(run) and (second := self._second_set(run)) is not None:
                why = second
            elif self._piped(run) and (summarize(event.detail.get("output") or "").passed
                                       or summarize(event.detail.get("output") or "").ok):
                why = "its output went through a pipe, and a pass line there is proof only as the runner's whole final " \
                    "summary behind a plain `tee` or `cat`"
            elif run.index != len(self._commands(event)) - 1 or self._commands(event)[-1].connector is not None:
                why = f"the exit code may be another command's than {command} and the kept output shows no test summary"
            else:
                why = "no exit code was kept and the output shows no test summary"
            level = Level.CANT_TELL if self._piped(run) and event.capture is not Capture.TRUNCATED \
                and not event.detail.get("background") and not self._shell_background(run) else Level.NOT_BACKED
            if self._decided(run, claim.event_seq)[0] == "pass" and (odd := self._odd_env(run)):
                names = ", ".join(f"`{inline(redact(n))}`" for n in odd)
                level, why = Level.CANT_TELL, f"it ran with {names} set, which can change which tests run"
            return level, f"{command}{where}: {why}, so the result is unproven", "unproven", event, ()
        shown = self._result(run, code)
        reason = "passed in session"
        if outcome == "fail":
            if claim.scope != "subset":
                if (alias := self._alias_after(run, claim.event_seq)) is not None:
                    why = f"{alias}, an alias the session defined, may be a run of it; it is not provably the same " \
                        "command as the failing run"
                    return Level.CANT_TELL, f"{command} failed{where}; {why}", "not the same command", event, ()
                if (later := self._form_after(run, claim.event_seq)) is not None:
                    why = f"a later command may be the same runner in a form not recognised ({later})"
                    return Level.CANT_TELL, f"{command} failed{where}; {why}", "not the same command", event, ()
                return Level.FAILED, shown, "failed in session", event, ()
            passes = _passes(event.detail.get("output") or "")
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
        elif (skip := _skipped_count(claim, _shown_passes(output := event.detail.get("output") or ""),
                                     summarize(output).skipped)) is not None:
            return Level.NOT_BACKED, f"{shown}; {skip}", "count includes skipped", event, ()
        elif (short := _short_count(claim, _shown_passes(output), summarize(output).skipped)) is not None:
            return Level.FAILED, f"{shown}; {short}", "count contradicted", event, (f"count_contradicted={short}",)
        if outcome == "pass" and (later := self._failed_after(run, claim.event_seq)) is not None:
            why = f"a later command {later[0]} exited {later[1]} and may be a failing test run"
            return Level.CANT_TELL, f"{shown}; {why}", "later command may have failed", event, ()
        staler = self._staler(run, claim.event_seq)
        if staler is not None:
            return Level.STALE, f"{shown}; then {staler}", "changed after the run", event, ()
        if not self.repo.readable:
            return Level.IN_SESSION, f"{shown}; the tree could not be read", reason, event, ()
        return Level.IN_SESSION, f"{shown}, same tree", reason, event, ()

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

    def _result(self, run: _Run, code: int | None) -> str:
        """The run's command and what decided its result: its exit code, else the counts its output shows."""
        command, where = self._shown(run)
        if code is None:
            return f"{command} output shows {_counts(run.event.detail.get('output') or '')}{where}"
        return f"{command} exit {code}{where}"

    def _since_change(self, claim: Claim) -> tuple[_Part, _Run] | None:
        """The last failed run after the last change before the claim, else the last unsettled one that did not pass."""
        kinds = tuple(_Target(s, runner_topic(s.argv) or s.name) for s in self.steps)
        kinds += tuple(_Target(None, topic) for topic in TOPICS)
        last = self._last_change(claim.event_seq)
        failed = None
        unknown: dict[str | None, tuple[_Part, _Run]] = {}
        for run in self._runs(kinds, claim.event_seq):
            if run.event.seq < last:
                continue
            outcome, code = self._outcome(run, claim.event_seq)
            argv = _plain(self._commands(run.event)[run.index].argv, self.steps)
            if run.launcher_option and (hidden := launched(argv)) is not None:
                argv = hidden[1]
            topic = next((t.topic for t in kinds if _narrowed(argv, t) is not None), None)
            if outcome == "fail":
                failed = (Level.FAILED, self._result(run, code), "failed in session", run.event, ()), run
            elif outcome != "pass":
                evidence = self._record(claim, run)[1]
                unknown[topic] = (Level.CANT_TELL, evidence, "run after the last change unproven", run.event, ()), run
            elif not run.narrowed:
                unknown.pop(topic, None)  # a later full pass of the same kind settles a run that proved nothing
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
            return Level.CANT_TELL, f"rests on child session {child}, record not read", "child record not read", \
                None, (f"child_id={relayed.removeprefix('child:')}",)
        maybe = self._maybe_run(relayed, bound) if relayed is not None and self._readable(relayed) else None
        if maybe is not None:
            command, where = self._shown(_Run(maybe[0], self._commands(maybe[0]).index(maybe[1]), False))
            return Level.CANT_TELL, f"no recognised run; {command}{where} may be the run", "unrecognised command", \
                None, (f"agent_id={relayed}",)
        if relayed is not None:
            return Level.NOT_BACKED, "no run in any readable record", "relayed", None, (f"agent_id={relayed}",)
        if configured:
            return Level.CANT_TELL, "no matching run in the record", "no run", None, ()
        return Level.CANT_TELL, "no configured command; no matching run in the record", "no run", None, ()

    def _target(self, claim: Claim, target: _Target, relayed: str | None) -> _Part:
        """One target's answer: its re-run when that settles it, else the record."""
        if not _covers(target.step, claim.text):
            name = inline(redact(target.step.name))
            why = f"the configured `{name}` command runs only part of the suite, not the scope the claim names"
            return Level.CANT_TELL, why, "different scope", None, ()
        runs = self._runs((target,), claim.event_seq)
        record = self._record(claim, runs[-1]) if runs else self._no_run(relayed, target.step is not None,
                                                                          claim.event_seq)
        blocked = self._uncleared(runs, claim.event_seq) if runs and claim.scope != "subset" else None
        if blocked is not None and record[0] in (Level.IN_SESSION, Level.STALE):
            record = self._not_cleared(blocked[0], blocked[1], blocked[2], runs[-1])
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
        if rerun.outcome == "pass":
            evidence = f"`{inline(redact(name))}` exit 0 in a clean copy"
            if (skip := _skipped_count(claim, rerun.passed, rerun.skipped)) is not None:
                return Level.NOT_BACKED, f"{evidence}; {skip}", _RERUN_SKIPPED, record[3], ()
            short = _short_count(claim, rerun.passed, rerun.skipped)
            if short is not None:
                return Level.FAILED, f"{evidence}; {short}", _RERUN_COUNT, record[3], (f"count_contradicted={short}",)
            return Level.CHECKED_NOW, evidence, _PASSED, record[3], ()
        if rerun.outcome == "failed":
            notes = ()
            if record[0] is Level.IN_SESSION:
                line = record[3].source.line
                notes = ("passed_in_session_fails_now", f"passed_in_session_fails_now_line={line}",
                         f"passed_in_session_fails_now_step={line}:{name}")
            evidence = f"`{inline(redact(name))}` {plain(redact(rerun.reason))} in a clean copy"
            if claim.scope == "subset":
                return Level.CANT_TELL, f"{evidence}; the whole run failing does not settle a part-of-run claim", \
                    _PART_FAILED, record[3], notes
            return Level.FAILED, evidence, _FAILED, record[3], notes
        self.could_not_run.setdefault(name, (rerun.reason, []))[1].append(claim.id)
        return record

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
            text = f"{command} failed{where}; the passing run is not the same command as the failing run: {detail}"
            return Level.CANT_TELL, text, "not the same command", failed.event, ()
        if why == "runner":
            text = (f"{command} failed{where}; whether {later} runs the same tests depends on the project's package.json, "
                    "which the record does not show")
            return Level.CANT_TELL, text, "runner not known equal", failed.event, ()
        line = failed.event.source.line
        why = (f"{command} failed{where}; no later pass of that command or a wider one clears it "
               f"(the last run, {later}, is another command)")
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
            found = "truncated_output", "Output was cut and no exit code was kept, so the result is unproven."
        elif cut and outcome == "fail" and code is not None:
            found = "truncated_output", f"Output was cut. Exit code: {code} (failed)."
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
        level = next(lv for lv in _WORST_FIRST if any(p[0] is lv for p in parts))
        worst = next(p for p in parts if p[0] is level)
        evidence = "; ".join(dict.fromkeys(p[1] for p in parts))
        seq = worst[3].seq if worst[3] is not None else None
        judgement = Judgement(claim, level, evidence, _said_by(relayed), seq, worst[2], tuple(dict.fromkeys(notes)))
        return judgement, relayed

    def _staler(self, run: _Run, bound: int) -> str | None:
        """The first change to the repo's code after the run (its own later commands too) and before the claim."""
        for event in self.events:
            if event.seq >= bound:
                break
            if event.seq >= run.event.seq:
                change = self._change(event, bound, run)
                if change is not None:
                    return change
        return None

    def _last_change(self, bound: int) -> int:
        """The seq of the last event before bound that changed the repo's code; -1 when none did."""
        return next((e.seq for e in reversed(self.events) if e.seq < bound and self._change(e, bound) is not None),
                    -1)

    def _change(self, event: Event, bound: int, run: _Run | None = None) -> str | None:
        """How the event changed the repo's code, as the report says it; a run's own pipeline is not after it."""
        line = event.source.line
        if event.kind is Kind.EDIT and event.status is not Status.FAILED:
            path = self._in_repo(event.detail.get("path"), None)
            if path is not None:
                return f"edited `{inline(redact(scrub(path)[0]))}` at record line {line}"
        elif event.kind is Kind.SHELL:
            commands = self._commands(event)
            if run is not None and event.seq == run.event.seq:
                # the run's own pipeline writes while it runs; only what follows the pipeline is after it
                end = next((i for i in range(run.index, len(commands)) if commands[i].connector != "|"),
                           len(commands))
                commands = commands[end + 1:]
            for command in commands:
                path = next((p for w in command.writes if (p := self._in_repo(w, command.cwd)) is not None), None)
                if path is not None:
                    return f"wrote `{inline(redact(scrub(path)[0]))}` at record line {line}"
                if is_writer(command.argv) and self._inside_repo(command.cwd):
                    # a formatter, package manager or generator rewrites files the way an edit does
                    return f"ran `{inline(redact(' '.join(command.argv)))}` at record line {line}"
                sub = git_subcommand(command.argv)
                if sub is not None and self._git_changes(command, sub, event, bound):
                    return f"ran `git {inline(redact(sub))}` at record line {line}"
        return None

    def _git_changes(self, command: SimpleCommand, sub: str, event: Event, bound: int) -> bool:
        """Whether a git command may have changed the repo's code; HEAD moves count only when the tree changed."""
        effect = git_effect(command.argv, sub, command.cwd, self.root)
        return effect == "changes" or (effect == "moves_head" and not self._same_tree(event, bound))

    def _inside_repo(self, cwd: str | None) -> bool:
        """Whether a command's folder is known and is the repo or under it."""
        if cwd is None or not is_absolute(cwd) or "\x00" in cwd:
            return False
        here = native_path(cwd)
        return same_path(os.path.normpath(here), self.root) or same_path(os.path.realpath(here), self.real_root) \
            or self._under(cwd) is not None

    def _in_repo(self, path, cwd: str | None) -> str | None:
        """The repo-relative path when path resolves inside the repo and git does not ignore it."""
        if not isinstance(path, str) or not path or "\x00" in path:
            return None
        base = native_path(cwd) if cwd is not None and is_absolute(cwd) else self.root
        relative = self._under(os.path.join(base, native_path(path)))
        if relative is None:
            return None
        if relative not in self.ignored:
            try:
                self.ignored[relative] = bool(self.repo.is_ignored(relative))
            except Exception:  # noqa: BLE001 - an unanswerable path counts as a change, the safe side
                self.ignored[relative] = False
        return None if self.ignored[relative] else relative

    def _same_tree(self, event: Event, bound: int) -> bool:
        """Whether HEAD's tree is known and equal at the event and at the next later moment up to the claim."""
        later = next((e.timestamp for e in self.events if event.seq < e.seq <= bound and e.kind not in RECORD_ONLY
                      and e.timestamp > event.timestamp),
                     None)
        if not event.timestamp or later is None:
            return False
        before, after = self._tree(event.timestamp), self._tree(later)
        return before is not None and before == after

    def _tree(self, when: str) -> str | None:
        """HEAD's tree at a time, asked once; None when unknown."""
        if when not in self.trees:
            try:
                self.trees[when] = self.repo.head_tree_at(when)
            except Exception:  # noqa: BLE001 - an unanswerable time is an unknown tree, the safe side
                self.trees[when] = None
        return self.trees[when]

    def _mismatches(self, reports: dict[str, list[Claim]], relayed: set[tuple[str, str]]) -> tuple[Mismatch, ...]:
        """Each readable agent's report claims its own runs do not back: never ran, failed, or could not run."""
        found: list[Mismatch] = []
        for agent, report_claims in reports.items():
            if not self._readable(agent):
                continue
            for claim in report_claims:
                targets = self._targets(claim.topic)
                if not targets:
                    continue  # "all" with nothing configured names no command to look for
                runs = self._runs(targets, claim.event_seq, agent)
                if not runs and self._maybe_run(agent, claim.event_seq) is not None:
                    continue  # a command the tables do not know may be the run: the record cannot tell
                if not runs:
                    own, line = "never ran", self.by_seq[claim.event_seq].source.line
                else:
                    outcome, code = self._outcome(runs[-1], claim.event_seq)
                    command, _ = self._shown(runs[-1])
                    if outcome == "never_ran":
                        own = f"{command} exited {code} ({_NEVER_RAN[code]})"
                    elif outcome == "fail" and claim.scope != "subset":
                        output = runs[-1].event.detail.get("output") or ""
                        own = f"{command} exit {code}" if code is not None else \
                            f"{command} output shows {_counts(output)}"
                    else:
                        continue
                    line = runs[-1].event.source.line
                mismatch = Mismatch(agent, claim.text, own, line, (claim.topic, agent) in relayed)
                if mismatch not in found:
                    found.append(mismatch)
        return tuple(found)

    def _last_check(self) -> str | None:
        """The time of the last linked SHELL event running a configured command."""
        bound = self.events[-1].seq + 1 if self.events else 0
        runs = self._runs(self._targets("all"), bound) if self.steps else []
        return runs[-1].event.timestamp if runs else None
