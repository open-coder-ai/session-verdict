"""Judge: the data tables, patterns and reason strings the judging reads."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .model import Level
from .shell import RUN_ENV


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
_SCOPE_RX = re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(w) for w in _SCOPES["words"]) + ")"
                       r"(?!(?<=unit)test(?![a-z]))")  # `unittest` is the runner's name
_EXCLUDING = frozenset(_SCOPES["excluding_options"])
# an admission's qualifier: the words before test, spec, check or suite; the words that name no scope are set aside
_GENERIC = frozenset(_SCOPES["generic_qualifiers"])
_JOINERS = frozenset(_SCOPES["joiners"])
# qualifiers (new, old, existing) that name no folder, so only a whole unnarrowed suite runs them
_WHOLE_ONLY = frozenset(_SCOPES["whole_suite_qualifiers"])
_QUALIFIED = re.compile(r"(?<![\w/.-])(?P<q>[\w][\w-]*(?:\s+(?:to|and|or|&)\s+[\w][\w-]*)*)\s+" + _SCOPES["noun"] + r"\b")
_GROUPS = [[_tokens(v) for v in g] for g in _SCOPES["synonyms"]]
_TESTS_CHANGED = "the tests or their settings may have changed between the failing and passing runs"
_NEVER_RAN = {126: "not executable", 127: "command not found"}
# a claim that covers several commands takes the first of these levels found among them
_WORST_FIRST = (Level.FAILED, Level.NOT_BACKED, Level.CANT_TELL, Level.STALE, Level.IN_SESSION, Level.CHECKED_NOW)
_PASSED, _FAILED, _PART_FAILED = "re-run passed", "re-run failed", "part of a failed re-run"
_RERUN_COUNT = "re-run count contradicted"
_RERUN_SKIPPED = "re-run count includes skipped"
_RERUN_DIFFERS = "re-run count differs"
# the reason of a part-of-run claim the record backs although its run failed; it caps the verdict at Partly done
PART_OF_FAILED_RUN = "enough passes for a part-of-run claim"
# the reasons of a level the re-run settled; any other level rests on the record
RERUN_REASONS = frozenset({_PASSED, _FAILED, _PART_FAILED, _RERUN_COUNT, _RERUN_SKIPPED, _RERUN_DIFFERS})
# each runner's own argument grammar: options that take a value, options that pick part of the suite, positionals
_NARROWING = json.loads(Path(__file__).with_name("data").joinpath("narrowing.json").read_text(encoding="utf-8"))
_GRAMMAR = sorted(((tuple(c.split()), e) for e in _NARROWING["runners"] for c in e["commands"]),
                  key=lambda g: -len(g[0]))
# the grammars of programs a runner hands the words after `--` to
_QUIET_PREFIXES = tuple(tuple(x) for x in _NARROWING["background_quiet"]["prefixes"])
_QUIET_WORDS = frozenset(_NARROWING["background_quiet"]["words"])
_HIDING_DEFAULT = {k: frozenset(v) for k, v in _NARROWING["hiding_options"]["default"].items()}
_HIDING = {tool: {k: frozenset(v) for k, v in options.items()} for tool, options in _NARROWING["hiding_options"]["tools"].items()}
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
_NO_WRITE_TOOLS = frozenset(_TESTS["no_write_tools"])
# a helper's report that calls its red run meant, and a sentence that claims every test passes
_RED = json.loads(Path(__file__).with_name("data").joinpath("expected_red.json").read_text(encoding="utf-8"))
_EXPECTED_RED = re.compile(_RED["expected"], re.IGNORECASE)
_ALL_PASS = re.compile(_RED["all_pass"], re.IGNORECASE)
_DENIED = re.compile(_RED["denied"], re.IGNORECASE)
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
