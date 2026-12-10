"""What you asked: the agent's list of asks (untrusted), each checked against the clean re-run and the change.

An ask is Met only when the test it cites is among the tests the clean re-run reported, passed there, and calls a
function in a changed, non-test source file. It is Not met when that test failed just now. Everything else is Not
shown. No text the agent wrote ever raises an ask to Met: the file names asks and test ids, and each fact comes from
the re-run or the repo.
"""
from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .gitrepo import GitError, Hunk, UnsafeRepoConfig, show_file
from .model import RerunResult
from .records import read_repo_file
from .rerun import NEEDS_PLUGIN
from .risk import is_test
from .text import inline, plain, untrusted

FILE = "asks.json"
MET, NOT_MET, NOT_SHOWN = "Met", "Not met", "Not shown"

_DATA = json.loads(Path(__file__).with_name("data").joinpath("asks.json").read_text(encoding="utf-8"))
_LIMITS = _DATA["limits"]
_W = _DATA["words"]
_BLANKS = re.compile(r"\s+")
# Fail closed: a hook, a plugin or a result-record writer anywhere in the tree could change a test's outcome, and the
# re-run's XML cannot show that. Any .py file naming one, or a pytest config that loads a plugin, ends all trust.
_HOOKS = re.compile(r"\bdef pytest_|hookwrapper|wrapper\s*=\s*True|pytest_plugins|record_xml_attribute|"
                    r"record_testsuite_property")
_PLUGIN_CONFIG = re.compile(r"(?<![\w-])-p[\s\w=:]|\bplugins\b|required_plugins")
_CONFIGS = frozenset({"pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"})
_PRUNED = frozenset({"node_modules", "site-packages", "__pycache__"})
_SKIP_MARKS = frozenset({"xfail"})
# the session's own changes to anything that could reach into pytest
_TAMPER = re.compile(r"_pytest|pluggy|hookimpl")


@dataclass(frozen=True)
class AskRow:
    """One row: Met, Not met or Not shown; ask is the raw text, evidence is already safe for a Markdown line."""

    status: str
    ask: str
    evidence: str


@dataclass(frozen=True)
class Asks:
    """The section: its rows and the sentences after them."""

    rows: tuple[AskRow, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Changed:
    """touched maps a changed non-test .py file to its changed top-level functions; edited maps every changed .py file
    to the new-side lines the change touched."""

    touched: dict[str, frozenset[str]]
    edited: dict[str, frozenset[int]]


def max_file_bytes() -> int:
    """The most bytes of asks.json that are read."""
    return _LIMITS["max_file_bytes"]


def _cut(text: str, limit: int) -> str:
    """text with runs of blanks made one space, cut to limit characters including the ellipsis."""
    text = _BLANKS.sub(" ", text).strip()
    return text if len(text) <= limit else text[:limit - 3] + "..."


def parse(raw: bytes | None) -> tuple[list[tuple[str, str | None]], str | None] | None:
    """The listed (ask, test) pairs and a note, or None when there is no file or it is not the expected shape.

    Only the keys ask and test are read; any other key, such as a status the agent wrote, is ignored.
    """
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    items = data.get("asks") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    pairs: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    cap = _LIMITS["max_asks"]
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("ask"), str):
            continue
        ask = _cut(item["ask"], _LIMITS["max_ask_chars"])
        if not ask or ask in seen:
            continue
        test = item.get("test")
        test = _cut(test, _LIMITS["max_test_chars"]) if isinstance(test, str) and test.strip() else None
        if len(pairs) == cap:
            return pairs, _W["cut"].format(n=cap)
        seen.add(ask)
        pairs.append((ask, test))
    return pairs, None


def collected(reruns: tuple[RerunResult, ...]) -> dict[str, str]:
    """Every test the re-runs reported, id to ok or fail. A failure anywhere is fail; ok only from a step that exited 0."""
    found: dict[str, str] = {}
    for r in reruns:
        if r.outcome == "could_not_run":
            continue
        for name, status in r.per_test:
            if status == "fail" or (r.exit_code == 0 and found.get(name) != "fail"):
                found[name] = status
    return found


def resolve(cite: str, tests: dict[str, str]) -> str | None:
    """The re-run's own id for a cited test: the id itself, or a bare name that ends exactly one id; else None."""
    if cite in tests:
        return cite
    if "::" in cite:
        return None
    hits = sorted(t for t in tests if t.rsplit("::", 1)[-1] == cite)
    return hits[0] if len(hits) == 1 else None


# -- what the change touched ----------------------------------------------------------------------------------------

def _tree(top: Path, path: str) -> ast.Module | None:
    """The parsed .py file in the working tree, or None when it is missing, too large or does not parse."""
    data = read_repo_file(top / path, _LIMITS["max_source_bytes"])
    if data is None:
        return None
    try:
        return ast.parse(data.decode("utf-8", errors="replace"))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _span(fn) -> range:
    """The lines a function definition covers."""
    return range(fn.lineno, (fn.end_lineno or fn.lineno) + 1)


def _before(top: Path, base: str, path: str) -> dict[str, str] | None:
    """The top-level functions of path at base as name to AST dump ({} when the file is new); None when unreadable."""
    try:
        data = show_file(top, base, path)
    except (GitError, UnsafeRepoConfig):
        return None
    if data is None:
        return {}
    try:
        tree = ast.parse(data.decode("utf-8", errors="replace"))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    return {n.name: ast.dump(n) for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def changed_functions(top: Path, hunks: list[Hunk], base: str) -> Changed:
    """The top-level functions of changed non-test .py files whose code changed (not only a comment or spacing), and
    every changed .py line."""
    lines: dict[str, set[int]] = {}
    for h in hunks:
        if h.path.endswith(".py"):
            lines.setdefault(h.path, set()).update(range(h.new_start, h.new_start + h.new_lines))
    touched: dict[str, frozenset[str]] = {}
    for path in sorted(lines):
        tree = None if is_test(path) else _tree(top, path)
        old = _before(top, base, path) if tree is not None else None
        if tree is None or old is None:
            continue
        names = frozenset(n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and
                          not lines[path].isdisjoint(_span(n)) and old.get(n.name) != ast.dump(n))
        if names:
            touched[path] = names
    return Changed(touched, {p: frozenset(v) for p, v in lines.items()})


def _module_matches(path: str, dotted: str) -> bool:
    """Whether the file at path is the module dotted names: its whole dotted path, or that path below a src folder."""
    stem = path.removesuffix(".py")
    stem = stem.removesuffix("/__init__")
    mine = stem.replace("/", ".")
    return bool(dotted) and (mine == dotted or (mine.startswith("src.") and mine[4:] == dotted))


def _bindings(tree: ast.Module) -> dict[str, tuple[str, str]]:
    """What each imported name is bound to: ("module", dotted) or ("from", dotted module, name); a name the file
    defines itself is dropped."""
    found: dict[str, tuple] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for a in node.names:
                found[a.asname or a.name.split(".")[0]] = ("module", a.name if a.asname else a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                found[a.asname or a.name] = ("from", node.module or "", a.name)
    for node in tree.body:
        own = [node.name] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else \
            [t.id for t in getattr(node, "targets", []) if isinstance(t, ast.Name)]
        for name in own:
            found.pop(name, None)
    return found


def _calls(fn) -> list[ast.Call]:
    """The calls in a function's own body; nested functions, lambdas and classes are not entered."""
    found: list[ast.Call] = []
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            found.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return found


def _chain(node) -> list[str] | None:
    """["a", "b", "c"] for the expression a.b.c made only of names and attributes; else None."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return parts[::-1]


def _touches(tree: ast.Module, fn, changed: Changed) -> bool:
    """Whether the test calls a changed top-level function: plain or aliased (from m import f), or module-qualified."""
    bound = _bindings(tree)
    for call in _calls(fn):
        parts = _chain(call.func)
        base = bound.get(parts[0]) if parts else None
        if base is None:
            continue
        # the module the called name lives in, and the function's name
        if base[0] == "from":
            where = (base[1], base[2]) if len(parts) == 1 else (f"{base[1]}.{base[2]}".strip("."), parts[1]) \
                if len(parts) == 2 else None
        else:
            where = (".".join([base[1], *parts[1:-1]]), parts[-1]) if len(parts) > 1 else None
        if where and any(_module_matches(path, where[0]) and where[1] in names for path, names in changed.touched.items()):
            return True
    return False


def _decorator_name(node) -> str:
    """The last name of a decorator, as in pytest.mark.xfail(strict=False) -> xfail."""
    node = node.func if isinstance(node, ast.Call) else node
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _asserts(fn) -> bool:
    """Whether the test's body has an assert, a pytest.raises or warns, or a self.assert* call."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name.startswith("assert") or name in ("raises", "warns"):
                return True
    return False


def _test_function(top: Path, test_id: str):
    """(path, tree, function) for a cited pytest id in a Python test file, or None when it is not exactly one."""
    parts = test_id.split("::")
    path = parts[0]
    if len(parts) < 2 or not path.endswith(".py") or ".." in PurePosixPath(path).parts or path.startswith("/") or \
            not is_test(path):
        return None
    tree = _tree(top, path)
    if tree is None:
        return None
    scope: list[ast.AST] = [tree]
    for name in parts[1:-1]:
        scope = [c for s in scope for c in ast.iter_child_nodes(s) if isinstance(c, ast.ClassDef) and c.name == name]
    target = parts[-1].split("[", 1)[0]
    found = [c for s in scope for c in ast.iter_child_nodes(s)
             if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)) and c.name == target]
    return (path, tree, found[0]) if len(found) == 1 else None


# -- the check ------------------------------------------------------------------------------------------------------

def _code(text: str) -> str:
    """Untrusted text as a code span for a Markdown line."""
    return "`" + inline(untrusted(text)) + "`"


def _judge(ask: str, cite: str | None, tests: dict[str, str], top: Path, changed: Changed | None) -> AskRow:
    """One agent-listed ask against the facts."""
    found = resolve(cite, tests) if cite is not None else None
    if found is not None and tests[found] == "fail":
        return AskRow(NOT_MET, ask, f"{_code(found)} {_W['failed']}")
    if cite is None:
        return AskRow(NOT_SHOWN, ask, _W["no_test"])
    if found is None:
        return AskRow(NOT_SHOWN, ask, f"{_code(cite)} {_W['not_run']}")
    if changed is None:
        return AskRow(NOT_SHOWN, ask, f"{_code(found)} {_W['no_change_list']}")
    where = _test_function(top, found)
    if where is None or not _touches(where[1], where[2], changed):
        return AskRow(NOT_SHOWN, ask, f"{_code(found)} {_W['no_touch']}")
    path, _, fn = where
    if any(_decorator_name(d) in _SKIP_MARKS for d in fn.decorator_list):
        return AskRow(NOT_SHOWN, ask, f"{_code(found)} {_W['xfail']}")
    added = not changed.edited.get(path, frozenset()).isdisjoint(_span(fn))
    if added and not _asserts(fn):
        return AskRow(NOT_SHOWN, ask, f"{_code(found)} {_W['no_assert']}")
    return AskRow(MET, ask, f"{_code(found)} {_W['met']}" + (f" {_W['added']}" if added else ""))


def _records_results(top: Path) -> bool:
    """Whether any .py file in the tree has a pytest hook, a plugin list or a result-record writer, or a pytest
    config loads a plugin."""
    for folder, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _PRUNED]
        for name in files:
            pattern = _HOOKS if name.endswith(".py") else _PLUGIN_CONFIG if name in _CONFIGS else None
            data = read_repo_file(os.path.join(folder, name), _LIMITS["max_source_bytes"]) if pattern else None
            if data is not None and pattern.search(data.decode("utf-8", errors="replace")):
                return True
    return False


def _changes_pytest(hunks: list[Hunk] | None) -> bool:
    """Whether the diff adds or changes a conftest.py, a test folder's __init__.py, or text naming _pytest, pluggy or
    hookimpl."""
    for h in hunks or []:
        name = PurePosixPath(h.path).name
        if name == "conftest.py" or (name == "__init__.py" and is_test(h.path)) or any(_TAMPER.search(x) for x in h.added):
            return True
    return False


def check(raw: bytes | None, reruns: tuple[RerunResult, ...], top: Path, hunks: list[Hunk] | None,
          base: str = "HEAD") -> Asks:
    """The section for one session; hunks is None when the changed files could not be listed (then no ask is Met)."""
    notes = [_W["untrusted"]] * any(r.results_untrusted for r in reruns)
    notes += [_W["records"]] * (not notes and _records_results(top))
    notes += [_W["changes"]] * (not notes and _changes_pytest(hunks))
    notes += [NEEDS_PLUGIN] * any(r.reason == NEEDS_PLUGIN for r in reruns)
    tests = {} if notes else collected(reruns)
    changed = changed_functions(top, hunks, base) if hunks is not None else None
    pairs, cut = parse(raw) or ([], _W["bad_file"] if raw is not None else None)
    rows = tuple(_judge(ask, cite, tests, top, changed) for ask, cite in pairs)
    notes += [cut] * bool(cut) + [_W["legend"]] * bool(rows)
    return Asks(rows, tuple(plain(untrusted(n)) for n in notes))
