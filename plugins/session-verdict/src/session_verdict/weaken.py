"""Weakened tests and planted runner settings: what stops a green re-run from reaching Done.

A re-run whose commands come from the base is only independent evidence while the files that decide what it runs
and what it checks are the files the base had. This module names, from the diff since the base:

* the runner-config files the session changed in a way that can change what the re-run runs or skips (config_weakened);
* the Python test files that lost test functions or checks (tests_weakened), counted by AST in the same bounded child
  process the formatter comparison uses.

Both are best-effort: a file that is too big, does not parse or cannot be compared is not counted, and a runner other
than pytest and npm is read only for lines that skip, ignore, exclude or disable. Nothing here runs anything from the
repo. Adding tests, adding checks, editing source and changing dependencies trip nothing.
"""
from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path, PurePosixPath

from . import detect as detect_mod
from .attribution import MAX_COMPARE_BYTES, MAX_COMPARE_FILES, MAX_COMPARE_TOTAL_BYTES, _child
from .gitrepo import Hunk, show_file
from .records import read_repo_file
from .risk import is_test
from .setting import Setting, Step

MAX_TEST_FILES = min(MAX_COMPARE_FILES, 200)
_DATA = json.loads(Path(__file__).with_name("data").joinpath("weaken.json").read_text(encoding="utf-8"))
# a changed line that turns tests off, in a runner's config or a conftest
_SUPPRESS = re.compile("|".join(_DATA["other_lines"]), re.IGNORECASE)
# a changed line, in a pytest section, that can change which tests run or whether a failure fails
_PYTEST_LINE = re.compile("|".join(f"(?:{p})" for p in _DATA["pytest_lines"]), re.IGNORECASE)
_HEADER = re.compile(r"^\s*\[+\s*([^\]]+?)\s*\]+\s*(#.*)?$")
_MAKEFILES = ("Makefile", "makefile", "GNUmakefile", "*.mk")
_PYTEST_FILES = ("pytest.ini",)
_SECTIONED = ("pyproject.toml", "setup.cfg", "tox.ini")


def _text(data: bytes | None) -> str | None:
    """A file's bytes as text, None when absent."""
    return None if data is None else data.decode("utf-8", errors="replace")


def _old(top: Path, base: str, path: str) -> str | None:
    """The file at the base commit."""
    return _text(show_file(top, base, path))


def _new(top: Path, path: str) -> str | None:
    """The file in the working tree: a plain file within the size limit, else None."""
    return _text(read_repo_file(top / path, MAX_COMPARE_BYTES))


def _section_of(text: str, number: int) -> str:
    """The header of the section that holds line number (1-based) of an INI or TOML text, lower-cased; "" before any."""
    here = ""
    for i, line in enumerate(text.split("\n"), 1):
        found = _HEADER.match(line)
        if found:
            here = found.group(1).lower()
        if i >= number:
            break
    return here


def _pytest_lines_changed(top: Path, base: str, path: str, hunks: list[Hunk]) -> bool:
    """Whether a changed line of an INI or TOML file is in a pytest section and can change which tests run or whether
    a failure fails (data/weaken.json). A section's own header being added or removed counts as a change of its lines."""
    old, new = _old(top, base, path), _new(top, path)
    for text, start, lines in ((o, h.old_start, h.removed) for h in hunks for o in (old,)):
        for k, line in enumerate(lines):
            if text is not None and "pytest" in _section_of(text, start + k) and _PYTEST_LINE.search(line):
                return True
    for text, start, lines in ((n, h.new_start, h.added) for h in hunks for n in (new,)):
        for k, line in enumerate(lines):
            if text is not None and "pytest" in _section_of(text, start + k) and _PYTEST_LINE.search(line):
                return True
    return False


def _scripts(text: str | None):
    """The `scripts` object of a package.json text; None when it holds none or is not JSON."""
    try:
        data = json.loads(text or "")
    except (ValueError, RecursionError):
        return None
    return data.get("scripts") if isinstance(data, dict) else None


def _changed(top: Path, base: str, path: str, hunks: list[Hunk]) -> bool:
    """Whether the changes to one runner-config file can change what the re-run runs or skips."""
    name = PurePosixPath(path).name
    if name == "package.json":
        return _scripts(_old(top, base, path)) != _scripts(_new(top, path))
    if any(fnmatch.fnmatchcase(name, g) for g in _MAKEFILES):
        return True
    if name in _PYTEST_FILES:
        return any(_PYTEST_LINE.search(line) for h in hunks for line in (*h.removed, *h.added))
    if name in _SECTIONED:
        return _pytest_lines_changed(top, base, path, hunks)
    if name == "conftest.py":
        return any(h.removed or any(_SUPPRESS.search(line) for line in h.added) for h in hunks)
    if name == "go.mod":
        return False
    return any(_SUPPRESS.search(line) for h in hunks for line in (*h.removed, *h.added))


def _uses_make(steps: tuple[Step, ...]) -> bool:
    """Whether a command to re-run starts with make."""
    return any(PurePosixPath(s.argv[0].replace("\\", "/")).name.lower() in ("make", "gmake") for s in steps if s.argv)


def config_weakened(top: Path, base: str, setting: Setting, hunks: list[Hunk]) -> tuple[str, ...]:
    """The runner-config files changed since the base in a way that can change what the re-run runs or skips, in path
    order. The files are those of the runners the base has (or the commands name)."""
    steps = (*setting.setup, *setting.commands)
    at_base = detect_mod.detect(detect_mod.BaseTree(top, base))
    runners = at_base + tuple(s for s in setting.commands if s.name not in {d.name for d in at_base})
    candidates = list(detect_mod.config_changed(runners, [h.path for h in hunks]))
    if _uses_make(steps):
        candidates += [h.path for h in hunks if any(fnmatch.fnmatchcase(PurePosixPath(h.path).name, g)
                                                    for g in _MAKEFILES)]
    found = []
    for path in dict.fromkeys(candidates):
        if _changed(top, base, path, [h for h in hunks if h.path == path]):
            found.append(path)
    return tuple(found)


def tests_weakened(top: Path, base: str, hunks: list[Hunk]) -> tuple[str, ...]:
    """The changed Python test files that lost test functions or checks since the base, in path order. A check is an
    assert that can fail, an assert* or fail() call, or a raises or warns block. A file counts when a test it keeps has
    fewer checks, or when it has fewer tests or checks and the changed test files together have fewer than before (so
    tests moved between files are not counted). Files that are too big or do not parse are not compared."""
    paths = sorted({h.path for h in hunks if h.path.endswith(".py") and is_test(h.path)})[:MAX_TEST_FILES]
    pairs, names, spent = [], [], 0
    for path in paths:
        old, new = _old(top, base, path), _new(top, path)
        if new is None and (top / path).exists():
            continue  # a file that is there but cannot be read is not compared
        old, new = old or "", new or ""
        if len(old) > MAX_COMPARE_BYTES or len(new) > MAX_COMPARE_BYTES or spent + len(old) + len(new) > \
                MAX_COMPARE_TOTAL_BYTES:
            continue
        spent += len(old) + len(new)
        pairs.append(["tests", old, new])
        names.append(path)
    if not pairs:
        return ()
    counts = []
    for answer in _child(pairs):
        parts = answer.split(":")
        counts.append(tuple(int(p) for p in parts) if len(parts) == 5 and all(p.isdigit() for p in parts) else None)
    seen = [(n, c) for n, c in zip(names, counts) if c is not None]
    tests_before = sum(c[0] for _, c in seen)
    tests_after = sum(c[2] for _, c in seen)
    checks_before = sum(c[1] for _, c in seen)
    checks_after = sum(c[3] for _, c in seen)
    fewer_overall = tests_after < tests_before or checks_after < checks_before
    return tuple(n for n, c in seen if c[4] or (fewer_overall and (c[2] < c[0] or c[3] < c[1])))


def reason(config: tuple[str, ...], tests: tuple[str, ...], shown) -> str:
    """The Partly done sentence for changed runner config and weakened tests; `shown` formats a list of paths."""
    parts = []
    if config:
        parts.append(f"the session changed {shown(config)}, which sets what the re-run runs or skips")
    if tests:
        parts.append(f"the session removed tests or checks from {shown(tests)}")
    return "nothing failed, but " + ", and ".join(parts) + ", so a green re-run is not independent evidence"
