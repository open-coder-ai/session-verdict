"""The inner steps of `make <target>` and `npm test` / `npm run <script>`, read from the file as text, never run."""
from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

from .records import read_repo_file

_DATA = json.loads(Path(__file__).with_name("data").joinpath("wrappers.json").read_text(encoding="utf-8"))
_TARGET = re.compile(r"^([^\s#:=][^:=#]*?)::?(?!=)")


def inner_steps(repo: Path, argv: tuple[str, ...]) -> tuple[tuple[tuple[str, ...], ...], str] | None:
    """The steps one level inside a make or npm command and the file they came from, or None when not found."""
    if not argv:
        return None
    program = os.path.basename(argv[0])
    if program == _DATA["make_program"]:
        return _make(repo, argv[1:])
    if program == _DATA["npm_program"]:
        return _npm(repo, argv[1:])
    return None


def _read(path: Path) -> str | None:
    """The text of a regular file that is not a symlink and not over the size limit, else None."""
    raw = read_repo_file(path, _DATA["max_file_bytes"])
    return None if raw is None else raw.decode("utf-8", errors="replace")


def _words(line: str) -> tuple[str, ...]:
    """The words of a command line; a line that will not split stays one element."""
    if len(line) > _DATA["max_split_chars"]:
        return (line,)
    try:
        return tuple(shlex.split(line))
    except ValueError:
        return (line,)


def _make(repo: Path, args: tuple[str, ...]) -> tuple[tuple[tuple[str, ...], ...], str] | None:
    """The recipe lines of the make target named in args, or None."""
    redirect = _DATA["make_redirect_options"]
    if any(a == o or a.startswith(o + "=") or (len(o) == 2 and a.startswith(o)) for a in args for o in redirect):
        return None
    operands = [a for a in args if not a.startswith("-") and "=" not in a]
    text = _read(repo / "Makefile")
    if not operands or text is None:
        return None
    target, found, steps, in_rule = operands[0], False, [], False
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\r")
        i += 1
        if line.startswith("\t"):
            if in_rule:
                pieces = [line]
                while pieces[-1].endswith("\\") and i < len(lines):
                    pieces[-1] = pieces[-1][:-1]
                    pieces.append(lines[i].rstrip("\r").lstrip("\t"))
                    i += 1
                line = " ".join(pieces)
                body = line.lstrip(_DATA["recipe_prefix_chars"])
                if body.strip():
                    steps.append(_words(body))
            continue
        if not line.strip() or line.startswith("#"):
            continue
        match = _TARGET.match(line)
        in_rule = match is not None and target in match.group(1).split()
        found = found or in_rule
    return (tuple(steps), "Makefile") if found else None


def _npm(repo: Path, args: tuple[str, ...]) -> tuple[tuple[tuple[str, ...], ...], str] | None:
    """The `&&` parts of the package.json script that an npm command runs, or None."""
    if len(args) >= 1 and args[0] in _DATA["npm_direct_scripts"]:
        name = args[0]
    elif len(args) >= 2 and args[0] in _DATA["npm_script_verbs"] and not args[1].startswith("-"):
        name = args[1]
    else:
        return None
    text = _read(repo / "package.json")
    if text is None:
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    script = scripts.get(name) if isinstance(scripts, dict) else None
    if not isinstance(script, str):
        return None
    parts = (p.strip() for p in script.split("&&"))
    return tuple(_words(p) for p in parts if p), "package.json"
