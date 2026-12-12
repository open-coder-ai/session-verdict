"""Judge: whether a step or an admission covers what a claim names."""

from __future__ import annotations

import re

from .claims import Admission
from .judge_data import _EXCLUDING, _GENERIC, _GRAMMAR, _GROUPS, _NARROWING, _QUALIFIED, _SCOPE_RX, _WHOLE_ONLY, _tokens
from .judge_picks import _own_args, _picks, _selection
from .setting import Step
from .shell import runner_topic, runner_words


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
