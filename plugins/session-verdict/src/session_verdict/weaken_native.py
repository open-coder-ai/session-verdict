"""Go and Rust test files: a test the base had that the session switched off, or removed.

weaken.py reads Python test files by AST. This reads `*_test.go` and `*.rs` by text, best-effort: comments and string
bodies are cut out first, then each test is found and its body, its skips and its switches compared with the base's.
Named, as in weaken.py, are the files where a kept test can no longer fail or may not run (`off`) and where tests the
base had are gone (`removed`):

* Go: `t.Skip`, `t.SkipNow`, `t.Skipf` (also through a helper the session wrote), a build constraint the file did not
  have or changed, a test moved to a file whose name carries an OS or architecture, a `TestMain` that no longer runs
  the tests, an `os.Exit` or a top-level `return` before the checks.
* Rust: `#[ignore]`, `#[should_panic]`, a `cfg` or `cfg_attr` on the test, on a module around it or on the file
  (`#![cfg(..)]`) other than plain `cfg(test)`, a top-level `return` or `process::exit`.

A skip, ignore or cfg the base already had, a new test with any of them, and edits to source are not named. Nothing
here runs anything from the repo.
"""
from __future__ import annotations

import re
import time
from pathlib import Path, PurePosixPath

_GO_TOKEN = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|`[^`]*`|'(?:\\.|[^'\\\n])+'", re.DOTALL)
_GO_FUNC = re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*\(", re.MULTILINE)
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
_RS_ITEM = re.compile(r"#!?\[|\bmod\s+\w+\s*\{|\bfn\s+(\w+)")
_RS_GAP = re.compile(r"\s*(?:(?:pub(?:\([^)]*\))?|async|unsafe|const|extern(?:\s*\"[^\"]*\")?)\s*)*")
_RS_TESTS = frozenset({"test", "rstest", "test_case", "quickcheck", "wasm_bindgen_test"})
_RS_EXIT = re.compile(r"\bprocess\s*::\s*exit\s*\(")
_RS_CHECK = re.compile(r"\b(?:assert|assert_eq|assert_ne|debug_assert|debug_assert_eq|debug_assert_ne|panic|unreachable"
                       r"|todo|unimplemented)\s*!|\.\s*(?:unwrap|expect|unwrap_err|expect_err)\s*\(")
_RETURN = re.compile(r"\breturn\b")
_RS_TOKEN = re.compile(
    r"""//[^\n]*|r(#*)"(?:.|\n)*?"\1|"(?:\\.|[^"\\])*"|"""
    r"""'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}|.)|[^\\'\n])'""")
MAX_DEPTH = 20
MAX_CHAIN = 5  # helper calls followed from a Go test to a skip: a helper that calls a helper ... this many levels
BUDGET_SECONDS = 5.0  # one file's scan; past it the file is not read and is named unchecked, never passed
_until = [0.0]


class Slow(Exception):
    """A scan used up its time."""


def _tick() -> None:
    if time.monotonic() > _until[0]:
        raise Slow


def _quiet(match: re.Match) -> str:
    """A cut comment is a space; a string keeps only its plain characters, so a cfg feature still tells apart."""
    text = match.group(0)
    if text.startswith(("//", "/*")):
        return " "
    body = text.strip("rb#'`\"")
    return '"' + re.sub(r"[^\w .:-]", "_", body)[:80] + '"'


def _rust_strip(text: str) -> str:
    """Rust text with line, nested block comments and string bodies cut."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith("/*", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if text.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            out.append(" ")
            continue
        found = _RS_TOKEN.match(text, i)
        if found and (text[i] != "r" or i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
            out.append(_quiet(found))
            i = found.end()
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _match(text: str, start: int, open_: str, close: str) -> int:
    """The index of the bracket that closes the one at start, or -1."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == open_:
            depth += 1
        elif text[i] == close:
            depth -= 1
            if depth == 0:
                return i
    return -1


def _early(body: str, check: re.Pattern) -> int:
    """How many `return`s, at any depth, come before the first check of a test body; 0 when it has no check."""
    first = check.search(body)
    return len(_RETURN.findall(body, 0, first.start())) if first else 0


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


# ---- Go ----

def _go_body(text: str, at: int) -> tuple[str, int] | None:
    """The body of the func whose parameter list opens at `at` (the text of the braces, and where it ends)."""
    close = _match(text, at, "(", ")")
    if close < 0:
        return None
    i = close + 1
    while i < len(text):
        if text[i] == "{" and not re.search(r"\b(?:struct|interface)\s*$", text[max(0, i - 12):i]):
            end = _match(text, i, "{", "}")
            return (text[i + 1:end], end) if end > 0 else None
        if text[i] == "\n" and re.match(r"\s*(?:func|type|var|const|import)\b", text[i + 1:i + 12]):
            return None
        i += 1
    return None


def _go_scan(raw: str) -> tuple[dict[str, dict], str]:
    """A Go test file's tests, by name ({skips, exits, body}), and its build constraint (squashed, "" when none)."""
    head = raw[:_GO_PACKAGE.search(raw).start()] if _GO_PACKAGE.search(raw) else ""
    gate = "|".join(_squash(m.group(1)) for m in _GO_BUILD.finditer(head))
    text = _GO_TOKEN.sub(_quiet, raw)
    funcs: dict[str, str] = {}
    for found in _GO_FUNC.finditer(text):
        _tick()
        body = _go_body(text, found.end() - 1)
        if body is not None:
            funcs[found.group(1)] = body[0]
    helpers = {n: b for n, b in funcs.items() if not _GO_TEST.match(n)}
    skippers: set[str] = set()
    for _ in range(MAX_CHAIN):  # a helper that skips, one that calls it, and so on, MAX_CHAIN levels
        _tick()
        calling = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(skippers))) + r")\s*\(") if skippers else None
        more = {n for n, b in helpers.items() if n not in skippers and (_GO_SKIP.search(b) or _GO_ALIAS.search(b)
                                                                       or (calling and calling.search(b)))}
        if not more:
            break
        skippers |= more
    calling = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(skippers))) + r")\s*\(") if skippers else None
    tests: dict[str, dict] = {}
    for name, body in funcs.items():
        _tick()
        if not _GO_TEST.match(name):
            continue
        skips = len(_GO_SKIP.findall(body)) + (len(calling.findall(body)) if calling else 0)
        skips += sum(len(re.findall(rf"\b{re.escape(a)}\s*\(", body)) for a in set(_GO_ALIAS.findall(body)))
        exits = 0 if name == "TestMain" else len(_GO_EXIT.findall(body)) + _early(body, _GO_CHECK)
        tests[name] = {"skips": skips, "exits": exits, "sigs": [], "body": _squash(body)}
    main = funcs.get("TestMain")
    if main is not None and (".Run(" not in main or "os.Exit(0)" in _squash(main)):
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
    while (m := re.compile(r"\s*#!\[").match(text, i)):
        close = _match(text, m.end() - 1, "[", "]")
        if close < 0:
            break
        if sig := _off_signature(text[m.end():close]):
            sigs.append(sig)
        i = close + 1
    return sigs


def _is_test_attr(attr: str) -> bool:
    name = re.match(r"\s*([\w:]+)", attr)
    return bool(name) and name.group(1).split("::")[-1] in _RS_TESTS


def _rs_walk(text: str, start: int, end: int, inherited: list[str], found: list[tuple[str, dict]], depth: int) -> None:
    """The test functions between start and end, each with the switches of the modules around it."""
    pending: list[str] = []
    last_end = i = start
    inherited = [*inherited, *_inner(text, start)]
    while i < end:
        _tick()
        item = _RS_ITEM.search(text, i, end)
        if item is None:
            return
        token = item.group(0)
        attached = _RS_GAP.fullmatch(text[last_end:item.start()]) is not None
        if token.startswith("#"):
            close = _match(text, item.end() - 1, "[", "]")
            if close < 0:
                return
            if token == "#[":
                pending = [*pending, text[item.end():close]] if attached else [text[item.end():close]]
            last_end = i = close + 1
            continue
        if not attached:
            pending = []
        own = [s for s in (_off_signature(a) for a in pending) if s]
        if token.startswith("mod"):
            close = _match(text, item.end() - 1, "{", "}")
            if close < 0 or depth >= MAX_DEPTH:
                return
            _rs_walk(text, item.end(), close, [*inherited, *own], found, depth + 1)
        else:
            stop = re.compile(r"[{;]").search(text, item.end(), end)
            if stop is None:
                return
            close = _match(text, stop.start(), "{", "}") if stop.group(0) == "{" else stop.start()
            if close < 0:
                return
            if stop.group(0) == "{" and any(_is_test_attr(a) for a in pending):
                body = text[stop.end():close]
                found.append((item.group(1), {"skips": 0,
                                              "exits": len(_RS_EXIT.findall(body)) + _early(body, _RS_CHECK),
                                              "sigs": [*inherited, *own], "body": _squash(body)}))
        last_end = i = close + 1
        pending = []


def _rs_scan(raw: str) -> tuple[dict[str, dict], str]:
    """A Rust file's tests, by name ({skips, exits, sigs, body}), and its file-level switches (squashed)."""
    text = _rust_strip(raw)
    found: list[tuple[str, dict]] = []
    gate = _inner(text, 0)
    _rs_walk(text, 0, len(text), [], found, 0)
    tests: dict[str, dict] = {}
    for name, info in found:
        have = tests.setdefault(name, {"skips": 0, "exits": 0, "sigs": [], "body": ""})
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
    return new["skips"] > old["skips"] or new["exits"] > old["exits"] or _gained(old["sigs"], new["sigs"])


def scan(path: str, text: str) -> tuple[dict[str, dict], str] | None:
    """The tests of one Go or Rust file's text, and its file-level gate; None when it could not be read in time or
    depth (the file is then named unchecked, never passed)."""
    _until[0] = time.monotonic() + BUDGET_SECONDS
    try:
        return _go_scan(text) if path.endswith(".go") else _rs_scan(text)
    except (Slow, RecursionError, ValueError, IndexError):
        return None


def judge(files: dict[str, tuple[dict, str, dict, str]]) -> dict[str, str]:
    """For each changed file as path -> (old tests, old gate, new tests, new gate), the files to name: `off` or
    `removed`. A test gone by name is excused by the same name, or the same body, in another changed file."""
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
        moved_to_suffix = match[0].endswith("_test.go") and _GO_SUFFIX.search(match[0]) and not _GO_SUFFIX.search(path)
        if _switched(info, match[2]) or moved_to_suffix:
            named.setdefault(path, "off")
    return named


def is_native_test(path: str) -> bool:
    """Whether a changed path is read here: a Go test file, or any Rust file."""
    return path.endswith(("_test.go", ".rs"))


def looks_like_test(path: str) -> bool:
    """A path to name when it cannot be read: a Go test file, or a Rust file in a test place or named like one."""
    name = PurePosixPath(path).name
    return path.endswith("_test.go") or "tests" in PurePosixPath(path).parts[:-1] or "test" in name


def read(top: Path, base: str, path: str, hunks, pair) -> tuple | None:
    """(old tests, old gate, new tests, new gate) of a changed file; None when it could not be read. `pair` is
    weaken._read_pair."""
    both = pair(top, base, path, hunks)
    if both is None:
        return None
    old, new = both
    if path.endswith(".rs") and "test" not in old and "test" not in new:
        return {}, "", {}, ""
    before, after = scan(path, old), scan(path, new)
    return None if before is None or after is None else (*before, *after)
