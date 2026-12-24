"""Rank the changed files HIGH / MEDIUM / LOW with one stated reason each, from signals kept in data/risk.json.

Every level comes from a rule in the data file: a schema migration, a dependency manifest or lockfile, a CI or workflow
file, a public interface path, a changed source file that no test mentions, the size of the change. A file with none
of them is LOW. Nothing here reads a transcript, and nothing is run.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .gitrepo import GitError, Hunk, UnsafeRepoConfig, _parse_diff, git, hunks_since, indexed, show_file
from .records import read_repo_file
from .shell_paths import _on_windows, under
from .text import untrusted

_DATA = json.loads(Path(__file__).with_name("data").joinpath("risk.json").read_text(encoding="utf-8"))
_LIMITS = _DATA["limits"]
_W = _DATA["words"]
HIGH, MEDIUM, LOW = (_DATA["levels"][k] for k in ("high", "medium", "low"))
_ORDER = {HIGH: 0, MEDIUM: 1, LOW: 2}
_SOURCE = frozenset(_DATA["source_extensions"])
_DOCS = frozenset(_DATA["docs_extensions"])
_TEST_DIRS = frozenset(_DATA["test_dirs"])
_GENERIC = frozenset(_DATA["generic_stems"])
_LOCKS = frozenset(_DATA["lockfiles"])
_SYMBOLS = tuple(re.compile(p) for p in _DATA["interface"]["symbols"])
_FLAG = re.compile(_DATA["interface"]["flags"])
_FLAG_CONTEXT = re.compile(_DATA["interface"]["flag_context"])
_CI_RULES = tuple((p["side"], re.compile(p["regex"]), re.compile(p["unless_added"]) if "unless_added" in p else None,
                  p["why"], bool(p.get("raw"))) for p in _DATA["ci"]["high_patterns"])
_BLOCK_KEY = re.compile(r"""^\s*(?:-\s+)?(?:(?:"[^"]*"|'[^']*'|[^\s#:'"][^#:\s]*(?:\s+[^#:\s]+)*)\s*:\s+)?[|>](?:[+-]?\d?|\d[+-])\s*(?:#.*)?$""")
_MOVED_NAMES = frozenset(_DATA["interface"]["moved_names"])
_BARE_ITEM = re.compile(r"^\s*-\s*[|>]")
_TAIL_COMMENT = re.compile(r"\s#.*$")
_WORD = re.compile(r"[A-Za-z0-9_]+")
_HASH_COMMENTS = frozenset(_DATA["comment_prefixes"]["hash"])
_SLASH_COMMENTS = frozenset(_DATA["comment_prefixes"]["slash"])
_NOT_MIGRATION = frozenset(_DATA["migrations"]["not_extensions"])
_NOT_MIGRATION_NAMES = frozenset(_DATA["migrations"]["not_names"])
_NOT_MIGRATION_DIRS = frozenset(_DATA["migrations"]["not_dirs"])
_MARKER = re.compile(r"\s#.*$")
_PEP508 = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*)$")
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
_TOML_KEY = re.compile(r'^([A-Za-z0-9_.-]+|"[^"]+")\s*=\s*(.*)$')
_TOML_HEAD = re.compile(r"^\[\[?([^\[\]]+)\]\]?$")
_VERSION = re.compile(r'\bversion\s*=\s*"([^"]*)"')


@dataclass(frozen=True)
class Change:
    """One changed file: its path, the counts of added and removed lines, and those lines."""

    path: str
    added: int
    removed: int
    added_lines: tuple[str, ...] = ()
    removed_lines: tuple[str, ...] = ()
    renamed_from: str | None = None
    added_at: tuple[int, ...] = ()


@dataclass(frozen=True)
class Row:
    """One ranked file: its level (HIGH, MEDIUM or LOW), its path and the one reason; raw, not yet escaped."""

    level: str
    path: str
    reason: str


@dataclass(frozen=True)
class ReadFirst:
    """The ranked files, HIGH first then MEDIUM then LOW, each level by path.

    note says what was not done for the files listed; unlisted says why the changed files could not be listed at all.
    """

    rows: tuple[Row, ...] = ()
    note: str | None = None
    unlisted: str | None = None


def shown(read_first: ReadFirst) -> tuple[tuple[Row, ...], str]:
    """The rows the report lists (at most rows_shown) and the sentence that says how many more there are."""
    cap = _LIMITS["rows_shown"]
    rows = read_first.rows
    rest = rows[cap:]
    if not rest:
        return rows, ""
    counts = {level: sum(1 for r in rest if r.level == level) for level in (HIGH, MEDIUM, LOW)}
    parts = ", ".join(f"{counts[level]} {level}" for level in (HIGH, MEDIUM, LOW))
    return rows[:cap], f"And {len(rest)} more, not shown: {parts}."


def changes_from(hunks: list[Hunk]) -> list[Change]:
    """One Change per path, in path order, from the hunks of a diff; added_at holds each added line's number."""
    by_path: dict[str, list[Hunk]] = {}
    for h in hunks:
        by_path.setdefault(h.path, []).append(h)
    return [Change(path, sum(len(h.added) for h in group), sum(len(h.removed) for h in group),
                   tuple(line for h in group for line in h.added), tuple(line for h in group for line in h.removed),
                   None, tuple(h.new_start + k for h in group for k in range(len(h.added))))
            for path, group in sorted(by_path.items())]


def is_test(path: str) -> bool:
    """Whether path is a test, or test data: under a test folder, or named like a test."""
    parts = PurePosixPath(path).parts
    name = parts[-1] if parts else ""
    return bool(_TEST_DIRS & set(parts[:-1])) or any(fnmatch.fnmatchcase(name, g) for g in _DATA["test_globs"])


def _matches(path: str, globs: list[str]) -> bool:
    """Whether path matches a glob, from the top of the repo or from any folder below it."""
    return any(fnmatch.fnmatchcase("/" + path, g if g.startswith("*") else "/" + g) for g in globs)


def _base(path: str) -> str:
    return PurePosixPath(path).name


def _suffix(path: str) -> str:
    return PurePosixPath(path).suffix.lstrip(".").lower()


def _plus_minus(c: Change) -> str:
    return f"+{c.added} -{c.removed}"


def _cut(text: str, limit: int) -> str:
    """text, or its first limit-3 characters and "..." when it is longer than limit."""
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _names(names: list[str]) -> str:
    """Up to names_named names joined, and how many more."""
    cap = _LIMITS["names_named"]
    text = ", ".join(_cut(n, _LIMITS["max_name"]) for n in names[:cap])
    return text + (f" and {len(names) - cap} more" if len(names) > cap else "")


# -- dependencies -------------------------------------------------------------------------------------------------

def _pep508(text: str) -> tuple[str, str] | None:
    """The name and version part of a requirement string; None when it names no package."""
    m = _PEP508.match(text.split(";", 1)[0].strip())
    return None if m is None else (m.group(1).lower().replace("_", "-"), m.group(2).strip())


def _package_json(text: str) -> dict[str, str] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    out: dict[str, str] = {}
    for section in _DATA["package_json_sections"]:
        block = data.get(section) if isinstance(data, dict) else None
        if isinstance(block, dict):
            for name, value in block.items():
                out.setdefault(str(name), str(value))
    return out


def _requirements(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = _MARKER.sub("", " " + raw).strip()
        if line and not line.startswith("-") and "://" not in line.split("@", 1)[0]:
            found = _pep508(line)
            if found:
                out.setdefault(*found)
    return out


def _go_mod(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    block = False
    for raw in text.splitlines():
        line = raw.split("//", 1)[0].strip()
        if block and line == ")":
            block = False
        elif line.startswith("require ("):
            block = True
        elif block or line.startswith("require "):
            fields = line.removeprefix("require ").split()
            if len(fields) >= 2:
                out.setdefault(fields[0], fields[1])
    return out


def _toml(text: str) -> dict[str, str]:
    """Dependencies from a pyproject.toml or Cargo.toml: arrays of requirement strings, and name = version tables."""
    out: dict[str, str] = {}
    table, array, current = "", False, None
    suffixes = tuple(_DATA["toml_table_suffixes"])
    for raw in text.splitlines():
        line = _MARKER.sub("", " " + raw).strip()
        if array:
            for s in _QUOTED.findall(line):
                found = _pep508(s)
                if found:
                    out.setdefault(*found)
            array = "]" not in _QUOTED.sub("", line)
            continue
        head = _TOML_HEAD.match(line)
        if head:
            table, current = head.group(1).strip(), None
            parts = table.split(".")
            for i, part in enumerate(parts[:-1]):
                if part in suffixes:
                    current = ".".join(parts[i + 1:])
                    out.setdefault(current, "")
            continue
        key = _TOML_KEY.match(line)
        if key is None:
            continue
        name, value = key.group(1).strip('"'), key.group(2).strip()
        if value.startswith("[") and (table in _DATA["toml_array_tables"] and (name in _DATA["toml_array_keys"] or
                                      table in ("project.optional-dependencies", "dependency-groups"))
                                      or table.startswith("tool.poetry.group")):
            rest = value[1:]
            for s in _QUOTED.findall(rest):
                found = _pep508(s)
                if found:
                    out.setdefault(*found)
            array = "]" not in _QUOTED.sub("", rest)
        elif current is not None and name == "version":
            out[current] = value.strip('"')
        elif table.split(".")[-1] in suffixes and name != "python":
            m = _VERSION.search(value)
            out.setdefault(name, m.group(1) if m else value.strip('"')[:60])
    return out


def _dependencies(kind: str, text: str | None) -> dict[str, str] | None:
    """The dependencies a manifest names; {} for no file; None when it could not be read."""
    if text is None:
        return {}
    reader = {"package_json": _package_json, "toml": _toml, "requirements": _requirements, "go_mod": _go_mod}[kind]
    found = reader(text)
    return None if found is None or len(found) > _LIMITS["max_dependencies"] else found


def _manifest_kind(path: str) -> str | None:
    name = _base(path)
    for entry in _DATA["manifests"]:
        if fnmatch.fnmatchcase(name, entry["glob"]):
            return entry["kind"]
    return None


def _dependency_rows(kind: str, old: str | None, new: str | None) -> tuple[str, str]:
    """The level and reason for a manifest, the dependency added or changed named."""
    before, after = _dependencies(kind, old), _dependencies(kind, new)
    if before is None or after is None:
        return MEDIUM, _W["manifest_unparsed"]
    added = [n for n in sorted(after) if n not in before]
    changed = [n for n in sorted(after) if n in before and after[n] != before[n]]
    removed = [n for n in sorted(before) if n not in after]
    cap = _LIMITS["dependencies_named"]

    def show(names: list[str], source: dict[str, str], arrow: dict[str, str] | None = None) -> str:
        def ver(v: str) -> str:
            return _cut(v, _LIMITS["max_version"])

        def nm(n: str) -> str:
            return _cut(n, _LIMITS["max_name"])

        parts = [(f"{nm(n)} {ver(arrow[n])} -> {ver(source[n])}".strip() if arrow else f"{nm(n)} {ver(source[n])}".strip())
                 for n in names[:cap]]
        return ", ".join(parts) + (f" and {len(names) - cap} more" if len(names) > cap else "")

    if added:
        text = f"{_W['manifest_added']}: {show(added, after)}"
        level, others = HIGH, len(changed) + len(removed)
    elif changed:
        text = f"{_W['manifest_changed']}: {show(changed, after, before)}"
        level, others = MEDIUM, len(removed)
    elif removed:
        return MEDIUM, f"{_W['manifest_removed']}: {show(removed, before)}"
    else:
        return LOW, _W["manifest_none"]
    return level, text + (f"; {others} other dependency changes" if others else "")


# -- one file -----------------------------------------------------------------------------------------------------

def _symbols(lines: tuple[str, ...]) -> set[str]:
    """The public names (no leading underscore) that these lines define."""
    found = set()
    for line in lines:
        for pattern in _SYMBOLS:
            m = pattern.match(line)
            if m and not m.group(1).startswith("_"):
                found.add(m.group(1))
    return found


def _interface(c: Change, kind: str, code: bool) -> tuple[str, str] | None:
    """The level and reason when this change removes, changes or adds part of the public interface.

    kind is "entry" (a CLI or plugin entry point), "exports" (a file that exports a package's names) or "other"; in
    an "other" file only a removal counts, and it is MEDIUM. A code file is judged by its flags and public names
    only; a file that is not code (a manifest, a skill, a launcher script) by whether any line changed.
    """
    old, new = _symbols(c.removed_lines), _symbols(c.added_lines)
    gone, changed, fresh = sorted(old - new), sorted(old & new), sorted(new - old)
    flags_old = {m for line in c.removed_lines if _FLAG_CONTEXT.search(line) for m in _FLAG.findall(line)}
    flags_new = {m for line in c.added_lines if _FLAG_CONTEXT.search(line) for m in _FLAG.findall(line)}
    removal = HIGH if kind != "other" else MEDIUM
    if gone:
        return removal, f"{_W['interface_removed']}: {_names(gone)}"
    if flags_old - flags_new:
        return removal, f"{_W['interface_flag_removed']}: {_names(sorted(flags_old - flags_new))}"
    if kind == "other":
        return None
    if changed:
        return MEDIUM, f"{_W['interface_changed']}: {_names(changed)}"
    if flags_new - flags_old:
        return MEDIUM, f"{_W['interface_flag_added']} {_names(sorted(flags_new - flags_old))}"
    if fresh:
        return MEDIUM, f"{_W['interface_new']} {_names(fresh)}"
    if kind == "entry" and not code:
        lines = [x for x in (*c.added_lines, *c.removed_lines) if x.strip()]
        if _suffix(c.path):
            return (MEDIUM, _W["interface_entry"]) if lines else None
        return (MEDIUM, _W["interface_entry"]) if any(not x.lstrip().startswith("#") for x in lines) else None
    return None


def _interface_kind(path: str) -> str:
    """"exports" for a file that exports a package's names, "entry" for an entry point, else "other"."""
    name = _base(path)
    if is_test(path):
        return "other"
    if name in _DATA["interface"]["export_names"]:
        return "exports"
    if name in _DATA["interface"]["entry_names"]:
        return "entry"
    # a folder glob (bin/, cli/, cmd/) names code and launcher scripts; docs, data and binaries in it are not interface
    if _matches(path, _DATA["interface"]["globs"]) and (_suffix(path) in _SOURCE or not _suffix(path)):
        return "entry"
    return "other"


def _moves_entry(path: str) -> bool:
    """Whether moving this file loses an entry or package path: a source file or launcher of that class, a skill or plugin file."""
    return _interface_kind(path) != "other" and (
        _suffix(path) in _SOURCE or not _suffix(path) or _base(path) in _MOVED_NAMES)


def _tokens(path: str, text: str) -> set[str]:
    """The words of a test file, with its comment-only lines left out."""
    suffix = _suffix(path)
    marks = ("#",) if suffix in _HASH_COMMENTS else ("//", "/*", "*") if suffix in _SLASH_COMMENTS else ()
    if marks:
        text = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith(marks))
    return set(_WORD.findall(text))


class _Tests:
    """Which test files name which words, built once from the test files' text."""

    def __init__(self, tests: dict[str, str]):
        self.words: dict[str, list[str]] = {}
        for path in sorted(tests):
            for word in _tokens(path, tests[path]):
                self.words.setdefault(word, []).append(path)

    def mentions(self, path: str) -> list[str] | None:
        """The test files that name this source file's module; None when its name is too generic to search for."""
        p = PurePosixPath(path)
        stem = p.stem
        if stem in _GENERIC:
            stem = p.parent.name
        parts = _WORD.findall(stem)
        if not parts or stem in _GENERIC:
            return None
        found = set(self.words.get(parts[0], ()))
        for part in parts[1:]:
            found &= set(self.words.get(part, ()))
        return sorted(found)


def _block_scalar_lines(text: list[str]) -> set[int]:
    """The 1-based numbers of the lines that are the content of a block scalar (`run: |`, `>-`, `| # c`).

    Content starts at the first non-blank line below the key and must sit deeper than the key's own column (the column
    of `run`, not of the `-` before it); the first line that is not blank and not that deep ends the scalar, so a
    comment back at the key column is a YAML comment.
    """
    inside: set[int] = set()
    key_column = content = -1
    for number, line in enumerate(text, 1):
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if key_column >= 0:
            if content < 0:
                content = indent if indent > key_column else -2
            if content >= 0 and indent >= content:
                inside.add(number)
                continue
            key_column = content = -1
        if _BLOCK_KEY.search(line):
            bare = _BARE_ITEM.match(line) is not None
            key_column, content = indent + (2 if line.lstrip().startswith("- ") and not bare else 0), -1
    return inside


def _ci_reasons(c: Change, text: str | None = None) -> list[str]:
    """What a CI file's change does that is HIGH: comments and names are not read, only the lines that act.

    A secrets expression is the exception: the runner expands `${{ }}` before a shell reads the line, so one after a
    shell # counts, and so does one on a # line inside a block scalar (or anywhere when the file text is not known).
    """
    def live(lines: tuple[str, ...]) -> list[str]:
        return [_TAIL_COMMENT.sub("", x) for x in lines if not x.lstrip().startswith("#")]

    lines = text.split("\n") if text is not None else None
    inside = _block_scalar_lines(lines) if lines is not None else set()
    known = lines is not None and len(c.added_at) == len(c.added_lines)

    def counts(line: str, number: int | None) -> bool:
        """A comment line counts when it is inside a block scalar, or when its place in the file is not known."""
        if not line.lstrip().startswith("#") or not known:
            return True
        return number in inside or lines[number - 1] != line if 0 < number <= len(lines) else True

    positions = c.added_at if known else (None,) * len(c.added_lines)
    raw = [x for x, number in zip(c.added_lines, positions) if counts(x, number)]
    added, removed = live(c.added_lines), live(c.removed_lines)
    found = []
    for side, pattern, unless, why, raw_rule in _CI_RULES:
        seen = raw if raw_rule else added if side == "added" else removed
        hit = any(pattern.search(x) for x in seen) and not (unless and any(unless.search(x) for x in added))
        if hit and why not in found:
            found.append(why)
    return found


def _rank_file(c: Change, *, old_text, new_text, tests: _Tests, tests_complete: bool,
               changed: frozenset[str]) -> Row:
    """The row for one changed file: the highest level any stated signal gives, else LOW with what the file is."""
    path, name = c.path, _base(c.path)
    if is_test(path):
        return Row(LOW, path, _W["test"] if _suffix(path) in _SOURCE else _W["test_data"])
    found: list[tuple[str, str]] = []
    mentions = tests.mentions(path) if tests_complete else None
    if mentions == [] and c.renamed_from:
        mentions = tests.mentions(c.renamed_from)
    kind = _manifest_kind(path)
    if (_matches(path.lower(), _DATA["migrations"]["globs"]) and name.lower() not in _NOT_MIGRATION_NAMES
            and _suffix(path) not in _NOT_MIGRATION and not _NOT_MIGRATION_DIRS & set(PurePosixPath(path).parts)):
        found.append((HIGH, _W["migration_untested"] if mentions == [] else _W["migration"]))
    if kind == "unread":
        found.append((MEDIUM, _W["manifest_unread"]))
    elif kind is not None:
        found.append(_dependency_rows(kind, old_text(path), new_text(path)))
    if name in _LOCKS:
        beside = any(_manifest_kind(p) is not None and PurePosixPath(p).parent == PurePosixPath(path).parent
                     for p in changed)
        found.append((LOW, _W["lock_with_manifest"]) if beside else (MEDIUM, _W["lock_alone"]))
    if _matches(path, _DATA["ci"]["globs"]):
        why = _ci_reasons(c, new_text(path))
        found.append((HIGH, f"{_W['ci_high']} {why[0]}") if why else (MEDIUM, _W["ci"]))
    kind_here = _interface_kind(path)
    code = _suffix(path) in _SOURCE
    if kind_here != "other" or code:
        hit = _interface(c, kind_here, code)
        if hit:
            found.append(hit)
    if c.renamed_from:
        # a removal is ranked by the class of the file it came out of, not of the file it was moved into
        kind_old = _interface_kind(c.renamed_from)
        old_hit = _interface(c, kind_old, _suffix(c.renamed_from) in _SOURCE) if kind_old != kind_here else None
        if old_hit and old_hit[1].startswith((_W["interface_removed"], _W["interface_flag_removed"])):
            found.append((old_hit[0], f"{old_hit[1]} ({_W['from_old']} {_cut(c.renamed_from, _LIMITS['max_path'])})"))
    if _suffix(path) in _SOURCE and kind is None:
        if new_text(path) is None and not c.added:
            found.append((MEDIUM, _W["deleted"]))
        elif mentions == []:
            big = c.added + c.removed >= _LIMITS["untested_high_lines"]
            found.append((HIGH if big else MEDIUM, f"{_W['untested']}, {_plus_minus(c)}"))
    if (kind is None and _suffix(path) in _SOURCE
            and c.added + c.removed >= _LIMITS["large_change_lines"]):
        found.append((MEDIUM, f"{_W['large']}, {_plus_minus(c)}"))
    if found:
        level, reason = min(found, key=lambda f: _ORDER[f[0]])
        return Row(level, path, reason)
    if _suffix(path) in _DOCS:
        return Row(LOW, path, _W["docs"])
    if c.renamed_from:
        return Row(LOW, path, f"{_W['renamed']} {_cut(c.renamed_from, _LIMITS['max_path'])}, {_plus_minus(c)}")
    if mentions:
        return Row(LOW, path, f"{_W['tested']}: {_cut(mentions[0], _LIMITS['max_path'])}")
    return Row(LOW, path, f"{_W['small']}, {_plus_minus(c)}" if c.added or c.removed else _W["binary"])


def rank(changes: list[Change], *, old_text=lambda path: None, new_text=lambda path: None,
         tests: dict[str, str] | None = None, tests_complete: bool = True, note: str | None = None,
         extra: tuple[Row, ...] = ()) -> ReadFirst:
    """Every changed file ranked: HIGH first, then MEDIUM, then LOW, each level in path order.

    old_text and new_text give a manifest's text before and after (None for no file); tests maps each test file's
    path to its text, and tests_complete says that every test file could be read; extra rows (renames) are added.
    Paths and reasons are cut to their limits after the order is fixed.
    """
    index = _Tests(tests or {})
    changed = frozenset(c.path for c in changes)
    rows = [_rank_file(c, old_text=old_text, new_text=new_text, tests=index, tests_complete=tests_complete,
                       changed=changed) for c in changes]
    ordered = sorted([*rows, *extra], key=lambda r: (_ORDER[r.level], r.path))
    return ReadFirst(tuple(Row(r.level, _cut(r.path, _LIMITS["max_path"]), _cut(r.reason, _LIMITS["max_reason"]))
                           for r in ordered), note)


def read_text(top: Path, path: str) -> str | None:
    """A changed file's text now, or None when it is no regular file of the repo or over the size limit."""
    return _read(top, path, _LIMITS["max_changed_bytes"])


# -- reading the repo ---------------------------------------------------------------------------------------------

def _inside(top: Path, path: str) -> Path | None:
    """top/path when it stays inside the repo after links are followed; else None."""
    real_top = os.path.realpath(top)
    real = os.path.realpath(top / path)
    return Path(top / path) if under(real, real_top) is not None else None


def _read(top: Path, path: str, cap: int) -> str | None:
    """The text of a regular file inside the repo, or None."""
    where = _inside(top, path)
    data = read_repo_file(where, cap) if where is not None else None
    return None if data is None else data.decode("utf-8", errors="replace")


def _moved_row(old: str, new: str) -> Row:
    """The row for a file moved with its bytes unchanged: LOW, but MEDIUM when it was an entry or package file."""
    if _moves_entry(old):
        return Row(MEDIUM, new, f"{_W['moved_entry']} {_cut(old, _LIMITS['max_path'])}")
    return Row(LOW, new, f"{_W['renamed']} {_cut(old, _LIMITS['max_path'])}, content unchanged")


def _git_renames(top: Path, start: str) -> list[tuple[int, str, str]]:
    """The (similarity, old, new) renames git itself pairs between start and the index and working tree (-M)."""
    try:
        raw = git(top, "diff", "-M", "--name-status", "-z", "--no-color", "--ignore-submodules=dirty", start, "--")
    except GitError:
        return []
    fields, found, i = raw.split("\0"), [], 0
    while i < len(fields):
        status = fields[i]
        if status[:1] == "R" and status[1:].isdigit() and i + 2 < len(fields):
            found.append((int(status[1:]), fields[i + 1], fields[i + 2]))
            i += 3
        else:
            i += 2 if status[:1] in "ACDMTUXB" and status else 1
    return found[:_LIMITS["max_rename_candidates"]]


def _renamed_change(top: Path, start: str, old: str, new: str) -> Change | None:
    """One Change for a file git paired as moved with edits: its edits only, so its defs are compared with the new path."""
    try:
        hunks = _parse_diff(git(top, "diff", "-U0", "-M", "--no-color", "--no-relative", "--src-prefix=a/",
                                "--dst-prefix=b/", "--ignore-submodules=dirty", start, "--", old, new))
    except GitError:
        return None
    if not hunks:
        return None
    added = [(x, h.new_start + k) for h in hunks for k, x in enumerate(h.added)]
    removed = [x for h in hunks for x in h.removed]
    added, removed = _keep_real_edits(added, removed)
    return Change(new, len(added), len(removed), tuple(x for x, _ in added), tuple(removed), old,
                  tuple(n for _, n in added))


def _keep_real_edits(added: list[tuple[str, int]], removed: list[str],
                     windows: bool | None = None) -> tuple[list[tuple[str, int]], list[str]]:
    """The edits that remain once a line that differs only by a `\\r` at its end is no edit. On Windows a file checked
    out with CRLF lines meets a base with LF lines; git then reports every line as edited. Unchanged off Windows."""
    if not _on_windows(windows):
        return added, removed
    gone, came = Counter(x.rstrip("\r") for x in removed), Counter(x.rstrip("\r") for x, _ in added)
    keep_added = []
    for text, number in added:
        if gone[text.rstrip("\r")] > 0:
            gone[text.rstrip("\r")] -= 1
        else:
            keep_added.append((text, number))
    keep_removed = []
    for text in removed:
        if came[text.rstrip("\r")] > 0:
            came[text.rstrip("\r")] -= 1
        else:
            keep_removed.append(text)
    return keep_added, keep_removed


def _split_renames(top: Path, start: str, changes: list[Change]) -> tuple[list[Change], tuple[Row, ...]]:
    """The changes with each moved file turned into one: a LOW row when its bytes are the same, else its edits.

    Git's own similarity (-M) pairs the files it can see as moved (renames it has in the index or a commit). A deleted
    path and a new path with identical bytes are paired too, which also covers a plain mv git has not seen yet.
    """
    cap = _LIMITS["max_changed_bytes"]
    by_path = {c.path: c for c in changes}
    rows: list[Row] = []
    used: set[str] = set()
    edited: list[Change] = []
    for score, old, new in _git_renames(top, start):
        if old not in by_path or new not in by_path:
            continue
        if score == 100:
            rows.append(_moved_row(old, new))
        else:
            change = _renamed_change(top, start, old, new)
            if change is None:
                continue
            edited.append(change)
        used |= {old, new}
    gone = [c.path for c in changes if c.path not in used and not os.path.lexists(top / c.path)]
    by_hash: dict[str, list[str]] = {}
    for path in gone[:_LIMITS["max_rename_candidates"]]:
        data = show_file(top, start, path)
        if data is not None and len(data) <= cap:
            by_hash.setdefault(hashlib.sha256(data).hexdigest(), []).append(path)
    for c in changes if by_hash else ():
        if c.path in used or c.path in gone or show_file(top, start, c.path) is not None:
            continue
        where = _inside(top, c.path)
        data = read_repo_file(where, cap) if where is not None else None
        sources = by_hash.get(hashlib.sha256(data).hexdigest()) if data is not None else None
        if sources:
            old = sources.pop(0)
            used |= {old, c.path}
            rows.append(_moved_row(old, c.path))
    kept = [c for c in changes if c.path not in used]
    return sorted([*kept, *edited], key=lambda c: c.path), tuple(rows)


def read_first(top: Path, start: str | None, has_commits: bool) -> ReadFirst:
    """The ranked files changed from start (or, with no start, HEAD) to the working tree; nothing is run."""
    if not has_commits:
        return ReadFirst((), unlisted="the project has no commits to compare")
    try:
        hunks = hunks_since(top, start or "HEAD")
        known = indexed(top)
    except UnsafeRepoConfig:
        return ReadFirst((), unlisted="git did not run on the project")
    except GitError as exc:
        return ReadFirst((), unlisted=f"git failed: {untrusted(exc)}")
    changes, renames = _split_renames(top, start or "HEAD", changes_from(hunks))
    cap = _LIMITS["max_test_bytes"]
    names = sorted({p for p in known | {c.path for c in changes} if is_test(p) and _suffix(p) in _SOURCE})
    tests: dict[str, str] = {}
    complete = len(names) <= _LIMITS["max_test_files"]
    for path in names[:_LIMITS["max_test_files"]]:
        text = _read(top, path, cap)
        if text is not None:
            tests[path] = text
        elif os.path.lexists(top / path):
            complete = False
    note = None if complete else "not every test file could be read, so no file is marked as untested"

    def new_text(path: str) -> str | None:
        return _read(top, path, _LIMITS["max_changed_bytes"])

    def old_text(path: str) -> str | None:
        if start is None:
            data = show_file(top, "HEAD", path)
        else:
            data = show_file(top, start, path)
        return None if data is None or len(data) > _LIMITS["max_changed_bytes"] else data.decode("utf-8", "replace")

    return rank(changes, old_text=old_text, new_text=new_text, tests=tests, tests_complete=complete, note=note,
                extra=renames)
