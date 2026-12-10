"""Read-only commands: a program and every option it carries are on the lists in data/read_only.json."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

_SPECS = json.loads(Path(__file__).with_name("data").joinpath("read_only.json").read_text(encoding="utf-8"))["commands"]
_SED_P = re.compile(r"(?:\d+|\$)(?:,(?:\d+|\$))?p|/[^/\\\n;{}]*/p")
_EXPANSION = re.compile(r"\$\([^)]*\)?|`[^`]*`?|[<>]\([^)]*\)?")


def expansion(text: str) -> str | None:
    """The first command or process substitution in the text, as written; None when there is none."""
    found = _EXPANSION.search(text)
    return found.group(0) if found else None


def _short(word: str, spec: dict, rest: list[str]) -> str | None:
    """The first letter of a short option word the spec does not list; a valued letter takes the rest or the next word."""
    body = word[1:]
    if spec.get("numeric") and body.isdigit():
        return None
    for k, letter in enumerate(body):
        if letter in spec.get("valued", ""):
            if k == len(body) - 1 and rest:
                rest.pop(0)
            return None
        if letter not in spec.get("flags", ""):
            return word
    return None


def _long(word: str, spec: dict, rest: list[str]) -> str | None:
    """The long option word when the spec does not list it; a valued one takes `=value` or the next word."""
    name, eq, _ = word.partition("=")
    if name in spec.get("long_valued", ()):
        if not eq and rest:
            rest.pop(0)
        return None
    return None if name in spec.get("long", ()) and not eq else word


def _option(word: str, spec: dict, rest: list[str]) -> str | None:
    """The option word when the spec does not list it, else None."""
    if word.startswith("--"):
        return _long(word, spec, rest)
    if word.startswith("-") and len(word) > 1:
        return _short(word, spec, rest)
    if spec.get("plus") and word.startswith("+") and len(word) > 1:
        return _short("-" + word[1:], spec, rest)
    return None


def _find(args: list[str], spec: dict) -> str | None:
    """The first find word off its list: an expression or option word, not a path or a value."""
    rest = list(args)
    while rest:
        word = rest.pop(0)
        if word in spec["valued"]:
            if rest:
                rest.pop(0)
        elif (word.startswith("-") or word in ("!", "(", ")")) and word not in spec["words"]:
            return word
    return None


def _sed(args: list[str]) -> str | None:
    """The first sed word off its list: only `-n` with one `p` script, then files."""
    if args[:1] != ["-n"] or len(args) < 2 or _SED_P.fullmatch(args[1]) is None:
        return " ".join(args[:2]) or "sed"
    return next((a for a in args[2:] if a.startswith("-") and a != "-"), None)


def _git(args: list[str], spec: dict) -> str | None:
    """The first git word off the lists: a subcommand that is not a read, or one of its options."""
    args = list(args)
    while args[:1] == ["--no-pager"]:
        args.pop(0)
    own = spec["per_command"].get(args[0]) if args else None
    if not args or (args[0] not in spec["commands"] and own is None):
        return args[0] if args else "git"
    rest = list(args[1:])
    if own is not None and "exact" in own:
        return None if rest in own["exact"] else " ".join(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            return None
        bad = _option(word, own or spec, rest)
        if bad is not None:
            return bad
    return None


def unlisted(argv: tuple[str, ...]) -> str | None:
    """What keeps a command from being read-only: its program, its subcommand or an option off the lists; else None."""
    if not argv:
        return None
    head, args = os.path.basename(argv[0]), list(argv[1:])
    spec = _SPECS.get(head)
    if spec is None:
        return head
    if spec.get("any"):
        return None
    if "exact" in spec:
        return None if args in spec["exact"] else " ".join(args) or head
    if "sed" in spec:
        return _sed(args)
    if head == "find":
        return _find(args, spec)
    if head == "git":
        return _git(args, spec)
    if head == "env" and any(not a.startswith("-") for a in args):
        return next(a for a in args if not a.startswith("-"))
    if head == "uniq" and len([a for a in args if not a.startswith("-")]) > 1:
        return "uniq"
    rest = list(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            return None
        bad = _option(word, spec, rest)
        if bad is not None:
            return bad
    return None
