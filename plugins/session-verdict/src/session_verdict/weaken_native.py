"""Go and Rust test files: a test the base had that the session switched off, or removed.

weaken.py reads Python test files by AST. This reads `*_test.go` and `*.rs` by text, best-effort: comments and string
bodies are cut out first by a hand scan, then each test is found and its body, its skips and its switches compared
with the base's. Named, as in weaken.py, are the files where a kept test can no longer fail or may not run (`off`) and
where tests the base had are gone (`removed`):

* Go: `t.Skip`, `t.SkipNow`, `t.Skipf` (also through helpers, followed MAX_CHAIN levels, and aliases such as
  `s := t.Skip`), a build constraint the file did not have or changed, a test moved to a file whose name carries an OS
  or architecture, a `TestMain` that no longer runs the tests, `os.Exit` or `log.Fatal`, a `return` before the first
  check.
* Rust: `#[ignore]`, `#[should_panic]`, a `cfg` or `cfg_attr` on the test, on a module around it or on the file
  (`#![cfg(..)]`) other than plain `cfg(test)`, `process::exit`, a `return` before the first check.

A `return` inside a closure or a function literal returns from that, so it is not counted. A skip, ignore or cfg the
base already had, a new test with any of them, and edits to source are not named. A file that cannot be read (it ran
past BUDGET_SECONDS, its brackets do not pair, it is too big) is named unchecked by the caller, never passed. Every
pattern here stays on one line or is applied once to the text, and the string and comment scan is linear, so no input
makes a scan outrun its bound. Nothing here runs anything from the repo: the one program started is the installed go,
asked for its version outside the project.
"""
from __future__ import annotations

import bisect
import functools
import os
import posixpath
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

from . import gitrepo
from .attribution import MAX_COMPARE_BYTES
from .records import read_repo_file

_GO_FUNC = re.compile(r"^[ \t]*func[ \t]+(?:\([^)\n]*\)[ \t]*)?([A-Za-z_]\w*)[ \t]*(?:\[[^\]\n]*\])?[ \t]*\(", re.MULTILINE)
_GO_LIT = re.compile(r"\bfunc\s*\(")
_GO_SKIP = re.compile(r"\.\s*(?:Skip|SkipNow|Skipf)\s*\(")
_GO_EXIT = re.compile(r"\bos\s*\.\s*Exit\s*\(|\bruntime\s*\.\s*Goexit\s*\(|\blog\s*\.\s*Fatal(?:f|ln)?\s*\(")
_GO_CHECK = re.compile(r"\.\s*(?:Error|Errorf|Errorln|Fatal|Fatalf|Fatalln|Fail|FailNow)\s*\(|\b(?:assert|require)\s*\.")
_GO_ALIAS = re.compile(r"\b(\w+)\s*:?=\s*[\w.]*\.\s*(?:Skip|SkipNow|Skipf)\s*(?=[;\n}])")
_GO_TEST = re.compile(r"Test(?![a-z])|Fuzz(?![a-z])")
_GO_BUILD = re.compile(r"^[ \t]*//\s*(?:go:build|\+build)\b(.*)$", re.MULTILINE)
_GO_PACKAGE = re.compile(r"^[ \t]*package\b", re.MULTILINE)
_GO_SUFFIX = re.compile(
    r"_(?:aix|android|darwin|dragonfly|freebsd|hurd|illumos|ios|js|linux|nacl|netbsd|openbsd|plan9|solaris|wasip1|"
    r"windows|zos|386|amd64|arm|arm64|loong64|mips|mipsle|mips64|mips64le|ppc64|ppc64le|riscv64|s390x|sparc64|wasm)"
    r"(?:_[a-z0-9]+)?_test\.go$")
_CALL = re.compile(r"\b(\w+)\s*\(")
_RS_ITEM = re.compile(r"#!?\[|\bmod\s+\w+\s*\{|\bfn\s+(\w+)")
_RS_GAP = re.compile(r"\s*(?:(?:pub(?:\([^)\n]*\))?|async|unsafe|const|extern(?:\s*\"[^\"\n]*\")?)\s*)*")
_RS_TESTS = frozenset({"test", "rstest", "test_case", "quickcheck", "wasm_bindgen_test"})
_RS_EXIT = re.compile(r"\bprocess\s*::\s*exit\s*\(")
_RS_CHECK = re.compile(r"\b(?:assert|assert_eq|assert_ne|debug_assert|debug_assert_eq|debug_assert_ne|panic|unreachable"
                       r"|todo|unimplemented)\s*!|\.\s*(?:unwrap|expect|unwrap_err|expect_err)\s*\(")
_RS_BAR = re.compile(r"\|[^|\n]{0,200}\|")
_RS_BODY = re.compile(r"\s*(?:->[^{;\n]{0,100})?\{")
_RS_BLOCK = re.compile(r"\basync\s+(?:move\s+)?\{|\bfn\s+\w+[^{;\n]{0,200}\{")
_RETURN = re.compile(r"\breturn\b")
# a block whose header is a condition: `if`, `else`, `match`, `switch`, `select` (its body may not run)
_BRACE = re.compile(r"\{")
_GUARD_HEAD = re.compile(r"\b(?:if|else|match|switch|select)\b[^{}]*$")
_SPECIAL_GO = re.compile(r"[/\"`']")
_SPECIAL_RS = re.compile(r"[/\"r']")
_INNER = re.compile(r"\s*#!\[")
_BRACKETS = re.compile(r"[()\[\]{}]")
MAX_DEPTH = 20
MAX_CHAIN = 5  # helper calls followed from a Go test to a skip: a helper that calls a helper ... this many levels
BUDGET_SECONDS = 5.0  # one file's scan; past it the file is not read and is named unchecked, never passed
_until = [0.0]
_pairs: list[dict[int, int]] = [{}]


class Stop(Exception):
    """A scan that cannot finish: out of time, or brackets that do not pair."""


def _tick() -> None:
    if time.monotonic() >= _until[0]:  # >=: a zero budget must stop even where the clock is coarse (Windows, Python 3.10)
        raise Stop


def _close(at: int) -> int:
    """The index of the bracket that closes the one at `at` (in the text being scanned), or -1."""
    return _pairs[0].get(at, -1)


def _pair_up(text: str) -> dict[int, int]:
    """Every bracket's partner, in one pass, a stack for each kind (so a `)` closes only a `(`)."""
    pairs: dict[int, int] = {}
    stacks: dict[str, list[int]] = {"(": [], "[": [], "{": []}
    opener = {")": "(", "]": "[", "}": "{"}
    for m in _BRACKETS.finditer(text):
        ch = m.group()
        if ch in stacks:
            stacks[ch].append(m.start())
        elif stacks[opener[ch]]:
            pairs[stacks[opener[ch]].pop()] = m.start()
    return pairs


def _plain(body: str) -> str:
    """A string kept as its plain characters only, so a cfg feature still tells apart and no bracket is left in it."""
    return '"' + re.sub(r"[^\w .:-]", "_", body[:80]) + '"'


def _strip(text: str, rust: bool) -> str:
    """The text with comments cut and string and char bodies reduced to plain characters; one pass, linear."""
    out: list[str] = []
    i, n = 0, len(text)
    dead: set[str] = set()  # raw string terminators known to be nowhere after this point
    special = _SPECIAL_RS if rust else _SPECIAL_GO
    while i < n:
        _tick()
        m = special.search(text, i)
        if m is None:
            out.append(text[i:])
            break
        out.append(text[i:m.start()])
        i = m.start()
        c = text[i]
        if c == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            out.append(" ")
            i = n if j < 0 else j
        elif c == "/" and text.startswith("/*", i):
            out.append(" ")
            if rust:
                depth, i = 1, i + 2
                while i < n and depth:
                    if text.startswith("/*", i):
                        depth, i = depth + 1, i + 2
                    elif text.startswith("*/", i):
                        depth, i = depth - 1, i + 2
                    else:
                        i += 1
            else:
                j = text.find("*/", i + 2)
                i = n if j < 0 else j + 2
        elif c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                if text[j] == "\\":
                    j += 1
                elif text[j] == "\n" and not rust:
                    break
                j += 1
            j = min(j, n)
            out.append(_plain(text[i + 1:j]))
            i = j + 1 if j < n and text[j] == '"' else j
        elif c == "`":
            j = text.find("`", i + 1)
            out.append('""')
            i = n if j < 0 else j + 1
        elif c == "r" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
            k = i + 1
            while k < n and text[k] == "#":
                k += 1
            end = '"' + "#" * (k - i - 1)
            j = -1 if k >= n or text[k] != '"' or end in dead else text.find(end, k + 1)
            if j < 0:
                if k < n and text[k] == '"':
                    dead.add(end)
                out.append("r")
                i += 1
            else:
                out.append(_plain(text[k + 1:j]))
                i = j + len(end)
        elif c == "'":
            j = text.find("'", i + 3, i + 14) if text[i + 1:i + 2] == "\\" else (i + 2 if text[i + 2:i + 3] == "'" else -1)
            if j > 0 and text[i + 1:i + 2] not in ("'", "\n"):
                out.append("''")
                i = j + 1
            else:
                out.append("'")
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _merged(spans: list[tuple[int, int]]) -> tuple[list[int], list[tuple[int, int]]]:
    """Spans sorted and joined where they overlap, with their starts."""
    out: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if out and a < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return [a for a, _ in out], out


def _cond(header: str) -> str:
    """A block header's condition, squashed: `if F() != 2 ` gives `F()!=2`; `} else if x ` gives `x`."""
    return _squash(re.sub(r"^\s*(?:else\s+)?if\b", "", header))


def _guards(text: str, lo: int, hi: int) -> list[tuple[int, int, str]]:
    """The blocks in text[lo:hi] whose header is a condition: (open brace, close brace, the condition, squashed)."""
    out = []
    for m in _BRACE.finditer(text, lo, hi):
        _tick()
        b = m.start()
        close = _close(b)
        if close < 0:
            continue
        start = text.rfind("\n", lo, b) + 1
        head = _GUARD_HEAD.search(text, max(lo, start), b)
        if head is not None:
            out.append((b, close, _cond(head.group(0))))
    return out


def _split_args(args: str) -> list[str]:
    """The top-level comma-separated parts of a macro's arguments."""
    parts, depth, cur = [], 0, ""
    for ch in args:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return [*parts, cur]


def _passing(text: str, lo: int, hi: int, first: re.Match) -> str | None:
    """The condition under which the check passes, squashed, when it can be read: `assert!(C)` passes on C,
    `assert_eq!(A, B)` on `A==B`, and a Go check under `if A != B {` on `A==B`. None otherwise."""
    if "!" in first.group(0):  # a Rust macro
        name = re.match(r"\w+", first.group(0)).group(0)
        open_at = text.find("(", first.end(), hi)
        close = _close(open_at) if open_at >= 0 else -1
        if close < 0:
            return None
        args = _split_args(text[open_at + 1:close])
        if name == "assert" and args:
            return _squash(args[0])
        if name == "assert_eq" and len(args) >= 2:
            return _squash(args[0]) + "==" + _squash(args[1])
        return None
    inside = [g for g in _guards(text, lo, hi) if g[0] < first.start() < g[1]]
    if not inside:
        return None
    cond = max(inside)[2]
    return cond.replace("!=", "==") if cond.count("!=") == 1 else None


def _early(text: str, lo: int, hi: int, check: re.Pattern, spans) -> int:
    """How many `return`s, at any depth but not inside a closure or function literal, come before the first check of
    a test body (text[lo:hi]); 0 when it has no check.

    A return under a condition equal to the check's passing condition (`if F() == 2 { return }` before
    `if F() != 2 { t.Fatal }`, or `if f() == 2 { return }` before `assert_eq!(f(), 2)`) is not counted: it returns only
    when the checked value is right, so the check still decides everything else. Any other condition, and no condition,
    is counted, including `if F() != 2 { return }` (docs/reference.md, the early return)."""
    first = check.search(text, lo, hi)
    if first is None:
        return 0
    passing = _passing(text, lo, hi, first)
    starts, cut = _merged(spans(text, lo, hi))
    guards = _guards(text, lo, first.start())
    count = 0
    for m in _RETURN.finditer(text, lo, first.start()):
        k = bisect.bisect_right(starts, m.start()) - 1
        if k >= 0 and m.start() < cut[k][1]:
            continue
        under = [cond for b, c, cond in guards if b < m.start() < c]
        if passing is not None and passing in under:
            continue
        count += 1
    return count


# ---- Go ----

def _brace_after(text: str, at: int, limit: int) -> int:
    """The `{` that opens a body after the parenthesis closed at `at`, on the same line (past the `struct{}` or
    `interface{}` of a result type); -1 when the line has none (a bodyless declaration or a func type)."""
    end = text.find("\n", at)
    stop = min(limit, len(text) if end < 0 else end)
    pos = at + 1
    while True:
        b = text.find("{", pos, stop)
        if b < 0:
            return -1
        if re.search(r"\b(?:struct|interface)\s*$", text[max(0, b - 12):b]):
            pos = _close(b) + 1
            if pos <= 0:
                return -1
            continue
        return b


def _go_span(text: str, at: int) -> tuple[int, int] | None:
    """The inside of the braces of the func whose parameter list opens at `at`; None for a func with no body."""
    close = _close(at)
    if close < 0:
        raise Stop
    b = _brace_after(text, close, len(text))
    if b < 0:
        return None
    end = _close(b)
    if end < 0:
        raise Stop
    return b + 1, end


def _go_spans(text: str, lo: int, hi: int) -> list[tuple[int, int]]:
    """The bodies of the function literals in text[lo:hi]: a `return` there returns from the literal."""
    spans = []
    for m in _GO_LIT.finditer(text, lo, hi):
        close = _close(m.end() - 1)
        b = _brace_after(text, close, hi) if close >= 0 else -1
        if b >= 0 and _close(b) >= 0:
            spans.append((b, _close(b)))
    return spans


def _go_parse(raw: str) -> tuple[str, str, dict[str, tuple[int, int]], dict[str, list[str]]]:
    """The file's stripped text, its build gate, its funcs (name -> body span) and each func's called names."""
    head = raw[:_GO_PACKAGE.search(raw).start()] if _GO_PACKAGE.search(raw) else ""
    gate = "|".join(_squash(m.group(1)) for m in _GO_BUILD.finditer(head))
    text = _strip(raw, False)
    _pairs[0] = _pair_up(text)
    funcs: dict[str, tuple[int, int]] = {}
    for found in _GO_FUNC.finditer(text):
        _tick()
        span = _go_span(text, found.end() - 1)
        if span is not None:
            funcs[found.group(1)] = span
    calls = {n: _CALL.findall(text, lo, hi) for n, (lo, hi) in funcs.items()}
    return text, gate, funcs, calls


def _go_skippers(text: str, funcs, calls, foreign: frozenset) -> set[str]:
    """The names that switch a test off when called: a skipping helper of this file (through MAX_CHAIN levels of
    helpers) or of the package's other files (`foreign`)."""
    skippers: set[str] = set(foreign)
    helpers = {n: funcs[n] for n in funcs if not _GO_TEST.match(n)}
    direct = {n for n, (lo, hi) in helpers.items() if _GO_SKIP.search(text, lo, hi) or _GO_ALIAS.search(text, lo, hi)}
    for _ in range(MAX_CHAIN):  # a helper that skips, one that calls it, and so on, MAX_CHAIN levels
        _tick()
        more = {n for n in helpers if n not in skippers and (n in direct or skippers.intersection(calls[n]))}
        if not more:
            break
        skippers |= more
    return skippers


def go_helpers(raw: str) -> frozenset[str]:
    """The helpers (functions that are not tests) of one Go test file that skip, for the other test files of its package.
    The caller sets the time budget."""
    text, _, funcs, calls = _go_parse(raw)
    return frozenset(_go_skippers(text, funcs, calls, frozenset()) - {n for n in funcs if _GO_TEST.match(n)})


def _go_scan(raw: str, foreign: frozenset = frozenset()) -> tuple[dict[str, dict], str]:
    """A Go test file's tests, by name ({skips, uncond, exits, body}), and its build constraint (squashed, "" when none).

    `skips` counts every skip a test makes (a t.Skip, or a call to a skipping helper, here or in `foreign`); `uncond`
    counts those not under a condition (an `if` block). A conditional skip made unconditional is a switch."""
    text, gate, funcs, calls = _go_parse(raw)
    skippers = _go_skippers(text, funcs, calls, foreign)
    tests: dict[str, dict] = {}
    for name, (lo, hi) in funcs.items():
        _tick()
        if not _GO_TEST.match(name):
            continue
        aliases = set(_GO_ALIAS.findall(text, lo, hi))
        guards = [(b, c) for b, c, _ in _guards(text, lo, hi)]
        marks = [m.start() for m in _GO_SKIP.finditer(text, lo, hi)]
        marks += [m.start() for m in _CALL.finditer(text, lo, hi) if m.group(1) in skippers or m.group(1) in aliases]
        uncond = sum(1 for at in marks if not any(b < at < c for b, c in guards))
        exits = 0 if name == "TestMain" else len(_GO_EXIT.findall(text, lo, hi)) + _early(text, lo, hi, _GO_CHECK, _go_spans)
        tests[name] = {"skips": len(marks), "uncond": uncond, "exits": exits, "sigs": [],
                       "body": _squash(text[lo:hi])}
    if "TestMain" in funcs:
        lo, hi = funcs["TestMain"]
        main = text[lo:hi]
        if ".Run(" not in main or "os.Exit(0)" in _squash(main):
            tests["TestMain"]["sigs"] = ["no-run"]
    return tests, gate


# ---- Rust ----

def _off_signature(attr: str) -> str | None:
    """What an attribute does to the test it sits on, or None when it does nothing to it: `ignore`, `should_panic`,
    or a cfg or cfg_attr other than plain cfg(test)."""
    flat = _squash(attr)
    name = re.match(r"([\w:]+)", flat)
    last = name.group(1).split("::")[-1] if name else ""
    if last in ("ignore", "should_panic"):
        return last
    if last == "cfg" and flat != "cfg(test)":
        return flat
    if last == "cfg_attr" and re.search(r"\b(?:ignore|should_panic)\b", flat):
        return flat
    return None


def _inner(text: str, start: int) -> list[str]:
    """The switches among the inner attributes `#![..]` at the head of a file or module body."""
    sigs, i = [], start
    while (m := _INNER.match(text, i)):
        close = _close(m.end() - 1)
        if close < 0:
            raise Stop
        if sig := _off_signature(text[m.end():close]):
            sigs.append(sig)
        i = close + 1
    return sigs


def _is_test_attr(attr: str) -> bool:
    name = re.match(r"\s*([\w:]+)", attr)
    return bool(name) and name.group(1).split("::")[-1] in _RS_TESTS


def _rs_spans(text: str, lo: int, hi: int) -> list[tuple[int, int]]:
    """The closures, async blocks and nested fns in text[lo:hi]: a `return` there returns from them."""
    spans = []
    for m in _RS_BLOCK.finditer(text, lo, hi):
        if _close(m.end() - 1) >= 0:
            spans.append((m.end() - 1, _close(m.end() - 1)))
    for m in _RS_BAR.finditer(text, lo, hi):
        k = m.start() - 1
        while k >= lo and text[k] in " \t\n":
            k -= 1
        if not (k < lo or text[k] in "(,={;:" or text[max(lo, k - 3):k + 1] == "move"):
            continue
        body = _RS_BODY.match(text, m.end(), hi)
        if body and _close(body.end() - 1) >= 0:
            spans.append((body.end() - 1, _close(body.end() - 1)))
        elif re.compile(r"\s*return\b").match(text, m.end(), hi):
            j = text.find(";", m.end(), hi)
            spans.append((m.end(), hi if j < 0 else j))
    return spans


def _rs_walk(text: str, start: int, end: int, inherited: list[str], found: list[tuple[str, dict]], depth: int,
             prefix: str = "") -> None:
    """The test functions between start and end, each with the switches of the modules around it, named by their module
    path (`a::same`), so two tests of one name in different modules are two tests."""
    pending: list[str] = []
    last_end = i = start
    inherited = [*inherited, *_inner(text, start)]
    while i < end:
        _tick()
        item = _RS_ITEM.search(text, i, end)
        if item is None:
            return
        token = item.group(0)
        attached = _RS_GAP.fullmatch(text, last_end, item.start()) is not None
        if token.startswith("#"):
            close = _close(item.end() - 1)
            if close < 0:
                raise Stop
            if token == "#[":
                pending = [*pending, text[item.end():close]] if attached else [text[item.end():close]]
            last_end = i = close + 1
            continue
        if not attached:
            pending = []
        own = [s for s in (_off_signature(a) for a in pending) if s]
        if token.startswith("mod"):
            close = _close(item.end() - 1)
            if close < 0 or depth >= MAX_DEPTH:
                raise Stop
            name = re.search(r"\w+", token[len("mod"):]).group(0)
            _rs_walk(text, item.end(), close, [*inherited, *own], found, depth + 1, f"{prefix}{name}::")
        else:
            stop = re.compile(r"[{;]").search(text, item.end(), end)
            if stop is None:
                raise Stop
            close = _close(stop.start()) if stop.group(0) == "{" else stop.start()
            if close < 0:
                raise Stop
            if stop.group(0) == "{" and any(_is_test_attr(a) for a in pending):
                lo = stop.end()
                found.append((prefix + item.group(1), {"skips": 0, "uncond": 0, "sigs": [*inherited, *own], "body": _squash(text[lo:close]),
                                              "exits": len(_RS_EXIT.findall(text, lo, close))
                                              + _early(text, lo, close, _RS_CHECK, _rs_spans)}))
        last_end = i = close + 1
        pending = []


def _rs_scan(raw: str) -> tuple[dict[str, dict], str]:
    """A Rust file's tests, by name ({skips, exits, sigs, body}), and its file-level switches (squashed)."""
    text = _strip(raw, True)
    _pairs[0] = _pair_up(text)
    found: list[tuple[str, dict]] = []
    gate = _inner(text, 0)
    _rs_walk(text, 0, len(text), [], found, 0)
    tests: dict[str, dict] = {}
    for name, info in found:
        have = tests.setdefault(name, {"skips": 0, "uncond": 0, "exits": 0, "sigs": [], "body": ""})
        have["exits"] += info["exits"]
        have["sigs"] += info["sigs"]
        have["body"] += info["body"]
    return tests, "|".join(sorted(gate))


# ---- judging ----

def _gained(old: list, new: list) -> bool:
    """Whether new holds an entry old does not (as a multiset)."""
    left = list(old)
    for item in new:
        if item in left:
            left.remove(item)
        else:
            return True
    return False


def _switched(old: dict, new: dict) -> bool:
    return (new["skips"] > old["skips"] or new.get("uncond", 0) > old.get("uncond", 0)
            or new["exits"] > old["exits"] or _gained(old["sigs"], new["sigs"]))


def scan(path: str, text: str) -> tuple[dict[str, dict], str] | None:
    """The tests of one Go or Rust file's text, and its file-level gate; None when it could not be read in time or
    depth (the file is then named unchecked, never passed)."""
    _until[0] = time.monotonic() + BUDGET_SECONDS
    try:
        return _go_scan(text) if path.endswith(".go") else _rs_scan(text)
    except (Stop, RecursionError, ValueError, IndexError):
        return None


_GOOS = frozenset({"aix", "android", "darwin", "dragonfly", "freebsd", "hurd", "illumos", "ios", "js", "linux",
                   "nacl", "netbsd", "openbsd", "plan9", "solaris", "wasip1", "windows", "zos"})
_GOARCH = frozenset({"386", "amd64", "arm", "arm64", "loong64", "mips", "mipsle", "mips64", "mips64le", "ppc64",
                     "ppc64le", "riscv64", "s390x", "sparc64", "wasm"})
_UNIX = frozenset({"aix", "android", "darwin", "dragonfly", "freebsd", "hurd", "illumos", "ios", "linux", "netbsd",
                   "openbsd", "solaris"})


def _platform() -> tuple[str, str]:
    """The GOOS and GOARCH the check runs on, as the go tool names them (best-effort from Python's view)."""
    goos = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, sys.platform)
    # not platform.machine(): on Windows it can start a shell to ask for the system's version
    machine = (os.uname().machine if hasattr(os, "uname") else
               os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE", "")).lower()
    goarch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
    return goos, goarch


def _name_allowed(stem: str, goos: str, goarch: str) -> bool:
    """Whether a Go file name's GOOS and GOARCH suffixes (`x_windows.go`, `x_linux_amd64.go`) match the platform."""
    parts = stem.split("_")
    if len(parts) >= 3 and parts[-2] in _GOOS and parts[-1] in _GOARCH:
        return parts[-2] == goos and parts[-1] == goarch
    if len(parts) >= 2 and parts[-1] in _GOOS:
        return parts[-1] == goos
    if len(parts) >= 2 and parts[-1] in _GOARCH:
        return parts[-1] == goarch
    return True


def _tokens(expr: str) -> list[str]:
    return re.findall(r"&&|\|\||!|\(|\)|[A-Za-z0-9_.]+", expr)


def _go_exe(top: Path) -> str | None:
    """The first go on an absolute PATH entry that is outside the project, found the way git is found; else None."""
    roots = gitrepo._all_roots(top, ())
    for entry in gitrepo.absolute_path(top).split(os.pathsep):
        found = shutil.which("go", path=entry)
        # Windows may answer from the current folder, as a relative path
        if found and os.path.isabs(found) and not gitrepo._inside(os.path.realpath(found), roots):
            return found
    return None


@functools.lru_cache(maxsize=1)
def _go_minor(top: Path) -> int | None:
    """The minor version of the installed Go toolchain (1.23 gives 23), None when there is no readable go tool.

    go is asked in an empty folder, with none of the caller's GO settings, to answer as installed and fetch nothing."""
    try:
        exe = _go_exe(top)
        if exe is None:
            return None
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GO")}
        env.update(PATH=gitrepo.absolute_path(top), GOTOOLCHAIN="local", GOENV="off", GOFLAGS="", GOWORK="off",
                   GOPROXY="off", GOSUMDB="off", GOVCS="*:off")
        out = subprocess.run([exe, "env", "GOVERSION"], cwd=gitrepo.no_hooks_dir(), env=env, capture_output=True,
                             text=True, timeout=30, check=False, stdin=subprocess.DEVNULL).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    found = re.match(r"go1\.(\d+)", out.strip())
    return int(found.group(1)) if found else None


def _build_true(expr: str, goos: str, goarch: str, go_minor: int | None) -> bool:
    """Whether a `//go:build` expression holds on the platform. A tag that is not set is false, as in the go tool; a
    release tag `go1.N` holds only when the installed toolchain is at least 1.N (an unknown toolchain holds none); an
    expression it cannot read is false too (the file is then not collected: fails closed)."""
    tokens = _tokens(expr)
    tags = {goos, goarch, "gc"} | ({"unix"} if goos in _UNIX else set())
    pos = 0

    def atom():
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError("expression ends early")
        tok = tokens[pos]
        pos += 1
        if tok == "!":
            return not atom()
        if tok == "(":
            value = orexpr()
            if pos >= len(tokens) or tokens[pos] != ")":
                raise ValueError("unclosed parenthesis")
            pos += 1
            return value
        if tok in ("&&", "||", ")"):
            raise ValueError("misplaced operator")
        release = re.fullmatch(r"go1\.(\d+)", tok)
        if release:
            return go_minor is not None and int(release.group(1)) <= go_minor
        return tok in tags

    def andexpr():
        nonlocal pos
        value = atom()
        while pos < len(tokens) and tokens[pos] == "&&":
            pos += 1
            value = atom() and value
        return value

    def orexpr():
        nonlocal pos
        value = andexpr()
        while pos < len(tokens) and tokens[pos] == "||":
            pos += 1
            value = andexpr() or value
        return value

    try:
        value = orexpr()
    except ValueError:
        return False
    return value and pos == len(tokens)


def go_collected(top: Path, path: str) -> bool:
    """Whether `go test` on this platform reads a `_test.go` file at this path: go skips a folder named testdata and any
    folder or file whose name starts with `_` or `.`; a file whose GOOS or GOARCH name suffix is another platform's,
    or whose `//go:build` line is false here, is not built (so its tests do not run)."""
    parts = path.split("/")
    if parts[-1].startswith(("_", ".")) or any(p.startswith(("_", ".")) or p == "testdata" for p in parts[:-1]):
        return False
    if _inside(top, path) is None:
        return False  # a path that leaves the repository is never read
    goos, goarch = _platform()
    if not _name_allowed(parts[-1][: -len("_test.go")], goos, goarch):
        return False
    text = _read(top / path) or ""
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("package "):
            break
        if stripped.startswith("//go:build "):
            return _build_true(stripped[len("//go:build "):], goos, goarch, _go_minor(top))
    return True


_RS_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)
_RS_MOD = re.compile(r"(?P<attrs>(?:#\[[^\]]*\]\s*)*)(?:(?<!\s)\s+)?(?:pub(?:\([^)]*\))?\s+)?mod\s+(?P<name>\w+)\s*;")
_RS_PATH_ATTR = re.compile(r"#\[\s*path\s*=\s*\"([^\"]+)\"\s*\]")
_RS_DISABLED = re.compile(r"cfg\s*\(\s*(?:any\s*\(\s*\)|false)\s*\)")
_RS_ROOT = re.compile(r"(^|/)(?:(?:src/)?(?:lib|main)\.rs|tests/[^/]+\.rs|src/bin/[^/]+\.rs|benches/[^/]+\.rs"
                      r"|examples/[^/]+\.rs)$")
_RS_WALK_LIMIT = 4000  # .rs files read to find the crate roots; more than this fails closed


def _inside(top: Path, rel: str) -> Path | None:
    """The absolute path of a repo-relative path when it stays inside the repository, else None."""
    if not rel or PurePosixPath(rel).is_absolute():
        return None
    root = top.resolve()
    target = (top / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target


def _rs_text(top: Path, rel: str) -> str | None:
    """A Rust file's code (comments cut) by its repo-relative path, None when it is not a plain file inside the repo."""
    target = _inside(top, rel)
    if target is None or not target.is_file():
        return None
    text = _read(target)
    return None if text is None else _RS_COMMENT.sub("", text)


def _rs_targets(top: Path, rel: str, code: str) -> list[str]:
    """The repo-relative files that `mod` declarations in one Rust file load, live ones only (not under
    `#[cfg(any())]` or `#[cfg(false)]`): `#[path]` is relative to the file's folder; otherwise a module is
    `<folder>/<name>.rs` or `<folder>/<name>/mod.rs`, where the folder is the file's own for a crate root or mod.rs, and
    the file's name without `.rs` folder otherwise."""
    here = PurePosixPath(rel)
    stem = here.name[: -len(".rs")]
    base = here.parent if (_RS_ROOT.search(rel) or here.name == "mod.rs") else here.parent / stem
    out = []
    for match in _RS_MOD.finditer(code):
        attrs = match.group("attrs") or ""
        if _RS_DISABLED.search(attrs):
            continue
        custom = _RS_PATH_ATTR.search(attrs)
        if custom:
            candidates = [(here.parent / custom.group(1)).as_posix()]
        else:
            name = match.group("name")
            candidates = [(base / f"{name}.rs").as_posix(), (base / name / "mod.rs").as_posix()]
        for candidate in candidates:  # the file need not exist yet: the declaration is what names it
            norm = posixpath.normpath(candidate)
            if _inside(top, norm) is not None:
                out.append(norm)
    return out


def _rs_reachable(top: Path) -> set[str] | None:
    """The Rust files a crate root reaches through `mod` declarations, found from every crate root in the repo (lib.rs,
    main.rs, tests, src/bin, benches, examples). None when the repo has too many Rust files to read (fails closed)."""
    roots, count = [], 0
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("target", "node_modules")]
        for name in filenames:
            if not name.endswith(".rs"):
                continue
            count += 1
            if count > _RS_WALK_LIMIT:
                return None
            rel = Path(os.path.relpath(os.path.join(dirpath, name), top)).as_posix()
            if _RS_ROOT.search(rel):
                roots.append(rel)
    seen: set[str] = set()
    queue = list(roots)
    while queue:
        rel = queue.pop()
        if rel in seen:
            continue
        seen.add(rel)
        code = _rs_text(top, rel)
        if code is not None:
            queue.extend(_rs_targets(top, rel, code))
    return seen


def rust_collected(top: Path, path: str) -> bool:
    """Whether `cargo test` compiles a Rust file at this path: a crate root (lib.rs, main.rs, a file in tests, src/bin,
    benches or examples), or a module that a `mod` declaration in a file a crate root reaches loads (`#[path]` followed).
    A declaration in a comment, under `#[cfg(any())]` or `#[cfg(false)]`, or in a file no crate root reaches, declares
    nothing. A path that leaves the repository is never read. Fails closed when the repo is too big to read."""
    path = posixpath.normpath(path.replace("\\", "/"))
    if _inside(top, path) is None:
        return False
    if _RS_ROOT.search(path):
        return True
    reachable = _rs_reachable(top)
    if reachable is None:
        return False
    return any(path in _rs_targets(top, rel, code) for rel in reachable
               if (code := _rs_text(top, rel)) is not None)


def _read(path: Path) -> str | None:
    """A small plain file's text, None when it cannot be read or is over the limit."""
    try:
        data = read_repo_file(path, MAX_COMPARE_BYTES)
    except OSError:
        return None
    return None if data is None else data.decode("utf-8", errors="replace")


def judge(files: dict[str, tuple[dict, str, dict, str]], top: Path) -> dict[str, str]:
    """For each changed file as path -> (old tests, old gate, new tests, new gate), the files to name: `off` or
    `removed`. A test gone by name is excused by the same name, or the same body, in another changed file, only when
    the runner still collects the file it moved to (`go_collected`, `rust_collected` in the repo at `top`). A test moved
    to a file the runner does not collect is gone from the run, so the file it left is `removed`."""

    def collected(path: str) -> bool:
        return rust_collected(top, path) if path.endswith(".rs") else go_collected(top, path)

    named: dict[str, str] = {}
    lost, added = [], []
    for path, (old, old_gate, new, new_gate) in files.items():
        if old and new_gate and new_gate != old_gate:
            named.setdefault(path, "off")
        if any(i["sigs"] == ["no-run"] for i in new.values()) and not any(i["sigs"] == ["no-run"] for i in old.values()):
            named.setdefault(path, "off")  # a TestMain, new here or changed, that never runs the package's tests
        for name, info in old.items():
            if name in new:
                if _switched(info, new[name]):
                    named.setdefault(path, "off")
            else:
                lost.append((path, name, info))
        added += [(path, name, info) for name, info in new.items() if name not in old]
    by_name = {}
    by_body = {}
    for entry in added:
        by_name.setdefault(entry[1], []).append(entry)
        by_body.setdefault(entry[2]["body"], []).append(entry)
    used: set[int] = set()
    for path, name, info in lost:
        match = next((e for e in by_name.get(name, []) if id(e) not in used), None) or \
            next((e for e in by_body.get(info["body"], []) if id(e) not in used), None)
        if match is None:
            named[path] = "removed"
            continue
        used.add(id(match))
        if not collected(match[0]):
            named[path] = "removed"
            continue
        moved_to_suffix = match[0].endswith("_test.go") and _GO_SUFFIX.search(match[0]) and not _GO_SUFFIX.search(path)
        if _switched(info, match[2]) or moved_to_suffix:
            named.setdefault(path, "off")
    return named


def is_native_test(path: str) -> bool:
    """Whether a changed path is read here: a Go test file, or any Rust file."""
    return path.endswith(("_test.go", ".rs"))


def _go_siblings(top: Path, path: str) -> list[str]:
    """The other `_test.go` files in the folder of a Go test file, repo-relative (the package's test files)."""
    folder = posixpath.dirname(path)
    try:
        names = sorted(p.name for p in (top / folder if folder else top).iterdir() if p.name.endswith("_test.go"))
    except OSError:
        return []
    return [posixpath.join(folder, n) if folder else n for n in names if (folder + "/" if folder else "") + n != path]


def native_paths(top: Path, hunks) -> list[str]:
    """The changed Go test files and Rust files (repo-relative), read and named as they are."""
    return sorted({h.path for h in hunks if is_native_test(h.path)})


def sibling_paths(top: Path, hunks) -> list[str]:
    """The Go test files of a changed Go test file's folder that did not change. Read too, because a skip helper edited
    in one file switches off the tests of its package that call it; named only when that switch is found."""
    changed = {h.path for h in hunks if is_native_test(h.path)}
    out: set[str] = set()
    for path in changed:
        if path.endswith("_test.go"):
            out.update(_go_siblings(top, path))
    return sorted(out - changed)


def _package_helpers(top: Path, base: str, path: str, hunks, pair) -> tuple[frozenset, frozenset] | None:
    """The skipping helpers in the other test files of a Go test file's package, as (base, working tree); None when a
    sibling cannot be read or scanned in time (the file is then named unchecked, never passed)."""
    changed = {h.path for h in hunks}
    sides: tuple[set, set] = (set(), set())
    for sibling in _go_siblings(top, path):
        both = pair(top, base, sibling, hunks)
        if both is None:
            return None
        old, new = both
        if sibling not in changed:
            old = new  # an unchanged file is the same on both sides
        for side, text in zip(sides, (old, new)):
            found = _helpers_of(text)
            if found is None:
                return None
            side.update(found)
    return frozenset(sides[0]), frozenset(sides[1])


def _helpers_of(text: str) -> frozenset | None:
    """go_helpers under its own time budget; None when the text cannot be read in time."""
    _until[0] = time.monotonic() + BUDGET_SECONDS
    try:
        return go_helpers(text)
    except (Stop, RecursionError, ValueError, IndexError, AttributeError):
        return None


def read(top: Path, base: str, path: str, hunks, pair) -> tuple | None:
    """(old tests, old gate, new tests, new gate) of a changed file; None when it could not be read. `pair` is
    weaken._read_pair."""
    both = pair(top, base, path, hunks)
    if both is None:
        return None
    old, new = both
    if path.endswith(".rs") and "test" not in old and "test" not in new:
        return {}, "", {}, ""
    if path.endswith("_test.go"):
        helpers = _package_helpers(top, base, path, hunks, pair)
        if helpers is None:
            return None
        before = _scan_go(path, old, helpers[0])
        after = _scan_go(path, new, helpers[1])
    else:
        before, after = scan(path, old), scan(path, new)
    return None if before is None or after is None else (*before, *after)


def _scan_go(path: str, text: str, foreign: frozenset) -> tuple[dict[str, dict], str] | None:
    """scan() for a Go test file with the helpers of its package's other files."""
    _until[0] = time.monotonic() + BUDGET_SECONDS
    try:
        return _go_scan(text, foreign)
    except (Stop, RecursionError, ValueError, IndexError):
        return None


# ---- Cargo manifests and Jest files ----

_CARGO_SECTION = re.compile(r"^\[\[?\s*([\w.-]+)\s*\]?\]")
_CARGO_TEST_OFF = re.compile(r"^test\s*=\s*false$")
_JS_TEST_FILE = re.compile(r"(?:^|/)(?:[^/]*\.(?:test|spec)\.(?:[cm]?[jt]sx?)|__tests__/[^/]+\.[cm]?[jt]sx?)$")
_JS_TOKEN = re.compile(r"""`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|/\*.*?\*/|//[^\n]*""", re.DOTALL)
# the Jest forms that run fewer tests than the file holds (skip, focus, and failing-as-pass): one name or its chain
_JS_OFF_FORM = re.compile(r"\b(?:(?:describe|it|test)\s*\.\s*(?:skip|only|failing)|x(?:describe|test|it)|f(?:describe|it))\b")


def cargo_test_off(text: str) -> int:
    """How many `test = false` lines sit in a `[lib]` or `[[test]]` table of a Cargo manifest: such a target is not
    run by `cargo test`, so the tests in it never run. A comment after the value is cut first."""
    section, count = "", 0
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith("["):
            found = _CARGO_SECTION.match(line)
            section = found.group(0).replace(" ", "") if found else ""
        elif section in ("[lib]", "[[test]]") and _CARGO_TEST_OFF.match(line.replace(" ", "")):
            count += 1
    return count


def is_js_test(path: str) -> bool:
    """Whether a changed path is a Jest test file read by text: `*.test.js`, `*.spec.ts` (any of the JS and TS
    extensions) or a file in a `__tests__` folder."""
    return _JS_TEST_FILE.search(path) is not None


def js_test_forms(text: str) -> dict[str, int]:
    """How many times each Jest form that runs fewer tests (`test.skip`, `it.only`, `xtest`, `test.failing`, ...)
    appears in a test file's code, comments and string bodies aside."""
    code = _JS_TOKEN.sub(lambda m: '""' if m.group(0)[0] in "`\"'" else " ", text)  # strings and comments emptied
    counts: dict[str, int] = {}
    for found in _JS_OFF_FORM.finditer(code):
        form = re.sub(r"\s", "", found.group(0))
        counts[form] = counts.get(form, 0) + 1
    return counts


def js_switched(old: str, new: str) -> bool:
    """Whether a Jest file has more of some form that runs fewer tests than the base had."""
    before, after = js_test_forms(old), js_test_forms(new)
    return any(count > before.get(form, 0) for form, count in after.items())
