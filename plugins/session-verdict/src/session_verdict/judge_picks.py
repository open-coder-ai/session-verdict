"""Judge: which tests a command line selects."""

from __future__ import annotations

import os
import posixpath
import re

from .judge_data import _GRAMMAR, _NON_RUNNING, _PASSED_THROUGH, _WHOLE_FOLDERS
from .shell import MAKE_KEPT, runner_topic, runner_words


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
