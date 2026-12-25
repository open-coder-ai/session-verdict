"""What you asked: the agent's list of asks (untrusted), each checked against the clean re-run and the change.

An ask is Met only when the test it cites is among the tests the clean re-run reported, passed there, and calls a
function in a changed, non-test source file. It is Not met when that test failed just now. Everything else is Not
shown. No text the agent wrote ever raises an ask to Met: the file names asks and test ids, and each fact comes from
the re-run or the repo.

An ask with no test may name a shape instead (file, untouched, command, pr, sent, spawned, touches), and a labelled
line of the seed prompt or a loaded instruction file (data/brief_labels.json) becomes the same asks. Rules settle
these from the action ledger, the events and the changed files: Met by a fact, Not met by a recorded contrary fact,
else Can't tell with the reason. No model or guess judges one, and no ask here has any effect on a verdict.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .actions import Fact, Ledger, _is_path, _runs_script, _same
from .attribution import SESSION_END_GRACE, _file_time, _seconds
from .detect import default_ignored
from .gitrepo import GitError, Hunk, UnsafeRepoConfig, indexed, show_file
from .model import RECORD_ONLY, Event, Kind, RerunResult, Status
from .readonly import unlisted
from .records import read_repo_file
from .rerun import NEEDS_PLUGIN, PLUGIN_RUN
from .risk import is_test
from .shell import parse as parse_shell
from .shell import unwrapped
from .shell_paths import is_absolute, native_path, path_key, program, same_path, under
from .shell_runners import runner_topic
from .text import inline, plain, untrusted

FILE = "asks.json"
MET, NOT_MET, NOT_SHOWN = "Met", "Not met", "Not shown"
CANT_TELL = "Can't tell"  # the status of an ask with no test that no fact settles; Not shown stays for the test asks

_DATA = json.loads(Path(__file__).with_name("data").joinpath("asks.json").read_text(encoding="utf-8"))
_LIMITS = _DATA["limits"]
_W = _DATA["words"]
_EXIT_PREFIX = re.compile(_DATA["exit_prefix"])
_HEAD_REF = re.compile(_DATA["head_ref"])
_HEAD_FLAG = re.compile(_DATA["head_flag"])
_NO_MATCH_HEADS = tuple(tuple(h.split()) for h in _DATA["no_match_heads"])
_SHAPES = ("file", "untouched", "command", "pr", "sent", "spawned", "touches")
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
    """The section: its rows and the sentences after them, the person's first request, and the notes that belong to
    What I could not see rather than to the asks (the re-run's own words)."""

    rows: tuple[AskRow, ...] = ()
    notes: tuple[str, ...] = ()
    request: str | None = None
    unseen: tuple[str, ...] = ()
    whole: str | None = None  # the request as typed, for the page: redacted, not yet escaped, lines kept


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


def _whole(request: str) -> str:
    """The request whole. Only one past `max_request_chars` is cut, after its last whole word, and says so."""
    text = untrusted(request).strip()
    limit = _LIMITS["max_request_chars"]
    if len(text) <= limit:
        return text
    kept = text[:limit + 1]
    cut = max((i for i, c in enumerate(kept) if c.isspace()), default=limit)
    return kept[:cut].rstrip() + f"\n[The rest is not shown: the request is over {limit} characters.]"


@dataclass(frozen=True)
class _Item:
    """One listed ask: its text, the test it cites, and the shape it names (kind and value) when it cites no test."""

    ask: str
    test: str | None
    shape: tuple[str, object] | None = None
    label: str | None = None


def _items(raw: bytes | None) -> tuple[list[_Item], str | None] | None:
    """The listed asks and a note, or None when there is no file or it is not the expected shape."""
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    items = data.get("asks") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    found: list[_Item] = []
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
        if len(found) == cap:
            return found, _W["cut"].format(n=cap)
        seen.add(ask)
        # a cited test keeps its old rules; a shape is read only when there is no test
        found.append(_Item(ask, test, None if test is not None else _shape_of(item)))
    return found, None


_KEY = re.compile(r"[^\w#/]+")
_APPROVAL = re.compile(r"^(?:" + "|".join(re.escape(h) for h in _DATA["approval_heads"]) + r")\b")
_NEGATED = re.compile(r"\b(?:" + "|".join(re.escape(n) for n in _DATA["negations"]) + r")\b[^.;!?\n]*", re.IGNORECASE)


def _key(text: str) -> str:
    """A text as its words, lower case, with punctuation and spacing dropped, padded with a space at each end so that a
    whole-word match is a plain substring test."""
    return f" {_KEY.sub(' ', text.lower()).strip()} "


def _turns(events: list[Event] | None) -> tuple[list[str], list[str]]:
    """(the original requests, the replies): the seed prompt and the loaded instruction files are the requests, and so is
    the first typed message when there is no seed prompt. Every later typed message is a reply."""
    seed, instructions, typed = [], [], []
    for e in events or ():
        text = e.detail.get("text")
        if not isinstance(text, str):
            continue
        if e.kind is Kind.PROMPT:
            seed.append(text)
        elif e.kind is Kind.INSTRUCTION:
            instructions.append(text)
        elif e.kind is Kind.HUMAN:
            typed.append(text)
    if seed:
        return seed + instructions, typed
    return instructions + typed[:1], typed[1:]


def _first_request(events: list[Event] | None) -> str | None:
    """The person's first request: the first prompt or typed message with text. A loaded instruction file is context,
    not a request."""
    for e in events or ():
        if e.kind in (Kind.PROMPT, Kind.HUMAN) and isinstance(e.detail.get("text"), str):
            return e.detail["text"]
    return None


def _reply_only(ask: str, originals: list[str], replies: list[str]) -> bool:
    """Whether a listed ask is only an approval the person typed later: its words are in a reply that opens with an
    approval (yes, ok, push it, I merged ...), and not in an original request outside a negated phrase. A later message
    that adds a requirement is not an approval, so its ask stays. "Do not push it." protects nothing."""
    key = _key(ask)
    if key.strip() == "" or any(key in _key(_NEGATED.sub(" ", text)) for text in originals):
        return False
    return any(key in _key(text) and _APPROVAL.match(_key(text).strip()) is not None for text in replies)


def _answer_only(ask: str, events: list[Event] | None) -> bool:
    """Whether a listed ask is only an answer given to the question tool: its words are in such an answer and in nothing
    the request, a typed message or an instruction file says. An answer that forbids something stays."""
    key = _key(ask)
    given = [a for e in events or () if e.kind is Kind.TOOL for a in e.detail.get("answers") or ()
             if key in _key(a)]
    if not key.strip() or not given or any(_NEGATED.search(text) for text in (ask, *given)):
        return False
    originals, replies = _turns(events)
    return not any(key in _key(_NEGATED.sub(" ", text)) for text in (*originals, *replies))


def parse(raw: bytes | None) -> tuple[list[tuple[str, str | None]], str | None] | None:
    """The listed (ask, test) pairs and a note, or None when there is no file or it is not the expected shape.

    The keys ask and test, and one shape key (file, untouched, command, pr, sent, spawned, touches), are read; any other
    key, such as a status the agent wrote, is ignored.
    """
    read = _items(raw)
    return None if read is None else ([(i.ask, i.test) for i in read[0]], read[1])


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
    if len(parts) < 2 or not path.endswith(".py") or ".." in PurePosixPath(path).parts or is_absolute(path) or \
            not is_test(path) or under(os.path.join(str(top), path), str(top)) is None:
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


# -- asks with no test: a shape the ledger can settle ----------------------------------------------------------------

_BRIEF = json.loads(Path(__file__).with_name("data").joinpath("brief_labels.json").read_text(encoding="utf-8"))
_BRIEF_LIMITS = _BRIEF["limits"]
_LABEL_TO = {label.lower(): spec["to"] for label, spec in _BRIEF["labels"].items()}
_LABEL_LINE = re.compile(
    _BRIEF["line_marker"] + "(" + "|".join(re.escape(k) for k in sorted(_BRIEF["labels"], key=len, reverse=True)) +
    r")\**[ \t]*(.*)$", re.IGNORECASE)
_BULLET = re.compile(_BRIEF["bullet"])
_SPLIT = re.compile(_BRIEF["split"])
_FENCE = re.compile(_BRIEF["fence"])
_TREE_CHANGERS = frozenset(_DATA["tree_changers"])
_INLINE = frozenset(_DATA["inline_interpreters"])
_CLAUSES = [(rule["shape"], re.compile(rule["pattern"], re.IGNORECASE), rule.get("expect"))
            for rule in _BRIEF["clauses"]]
_SOURCES = frozenset(_BRIEF["sources"])
_SPAN = re.compile(r"`[^`\n]*`")
_BASE_REF = re.compile(r'"base"\s*:\s*\{[^{}]*?"ref"\s*:\s*"([^"]{1,200})"')
_BASE_FLAG = re.compile(r"(?:--base[ =]|-B[ =]?|-f base=|--raw-field base=)['\"]?([^\s'\"]{1,200})")


@dataclass(frozen=True)
class _Ctx:
    """What the shapes are settled from: the repo, the changed files, the events and the ledger."""

    top: Path
    roots: tuple[str, ...]
    hunks: list[Hunk] | None
    events: list[Event] | None
    ledger: Ledger | None
    keys: dict
    base: str = "HEAD"


def _word(value, limit: int) -> str | None:
    """A non-empty string of at most limit characters with no NUL, else None."""
    return value if isinstance(value, str) and value.strip() and len(value) <= limit and "\0" not in value else None


def _shape_of(item: dict) -> tuple[str, object] | None:
    """(kind, value) of the first shape key an item names, the value in a normal form; (kind, None) when the value is
    not in the expected form; None when the item names no shape."""
    kind = next((k for k in _SHAPES if k in item), None)
    if kind is None:
        return None
    value, big = item[kind], _LIMITS["max_shape_chars"]
    if kind in ("file", "untouched"):
        word = _word(value, big)
        return kind, word.strip() if word else None
    if kind == "command":
        text = _word(value, _LIMITS["max_command_chars"])
        expect = item.get("expect", "exit 0")
        return kind, ({"command": text.strip(), "expect": expect} if text and expect in ("empty", "exit 0") else None)
    if kind == "pr":
        branch = value.get("branch") if isinstance(value, dict) else None
        base = value.get("base") if isinstance(value, dict) else None
        draft = value.get("draft") if isinstance(value, dict) else None
        good = isinstance(value, dict) and (draft is None or isinstance(draft, bool)) and all(
            x is None or _word(x, big) is not None for x in (branch, base))
        return kind, {"draft": draft, "branch": branch, "base": base} if good else None
    if kind == "sent":
        target = _word(value.get("to"), big) if isinstance(value, dict) else None
        most = value.get("max_words") if isinstance(value, dict) else None
        good = target is not None and (most is None or (isinstance(most, int) and not isinstance(most, bool) and
                                                         0 < most <= 10 ** 6))
        return kind, {"to": target, "max_words": most} if good else None
    if kind == "spawned":
        good = isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 1000
        return kind, value if good else None
    globs = [_word(g, big) for g in value] if isinstance(value, list) and 0 < len(value) <= _LIMITS["max_globs"] else []
    return kind, [g.strip() for g in globs] if globs and all(globs) else None


# -- paths and globs, in the repo that was checked ----------------------------------------------------------------

def _rel(path, roots: tuple[str, ...]) -> str | None:
    """A path as relative to the repo top, `/`-separated: None when it is outside every root, or is not a usable path.
    A Windows path may be a drive path, a Git Bash `/c/...` path, or use either slash (see shell.under)."""
    if not isinstance(path, str) or not path or "\0" in path:
        return None
    if is_absolute(path):
        norm, tops = os.path.normpath(native_path(path)), roots
    else:
        if os.path.splitdrive(path)[0]:  # a drive with no root (`C:a`) is relative to a folder this does not know
            return None
        norm = os.path.normpath(path)
        if norm == ".":
            return "."
        if norm == ".." or norm.startswith(".." + os.sep):
            return None
        norm, tops = os.path.join(roots[0], norm), roots[:1]
    for root in tops:
        if same_path(norm, root):
            return "."
        below = under(norm, root)
        if below is not None:
            return below
    return None


def _glob_ok(pattern: list[str], parts: list[str]) -> bool:
    """Whether path segments match glob segments: `**` as a whole segment takes any number; one pass of a table."""
    import fnmatch
    n, m = len(pattern), len(parts)
    table = [[False] * (m + 1) for _ in range(n + 1)]
    table[0][0] = True
    for i in range(1, n + 1):
        star = pattern[i - 1] == "**"
        for j in range(m + 1):
            if star:
                table[i][j] = table[i - 1][j] or (j > 0 and table[i][j - 1])
            elif j > 0:
                table[i][j] = table[i - 1][j - 1] and fnmatch.fnmatchcase(parts[j - 1], pattern[i - 1])
    return table[n][m]


def _matcher(pattern: str, roots: tuple[str, ...]):
    """A test of a repo-relative path against a path, a folder or a glob; None when the pattern is outside the repo."""
    rel = _rel(pattern, roots)
    if rel is None:
        return None
    if re.search(r"[*?\[]", rel):
        segments = rel.split("/")
        return lambda p: _glob_ok(segments, p.split("/"))
    return lambda p: rel == "." or p == rel or p.startswith(rel + "/")


# -- the judges, one per shape ------------------------------------------------------------------------------------

def _row(status: str, ask: str, evidence: str) -> AskRow:
    """A row with its evidence cut so one hostile path cannot make a line long."""
    return AskRow(status, ask, _cut(evidence, 600))


def _writes(ctx: _Ctx) -> list[Fact]:
    """The write and delete facts, in order."""
    return [f for f in ctx.ledger.facts if f.kind in ("write", "delete")] if ctx.ledger else []


def _inline_code(head: str, args: tuple[str, ...]) -> bool:
    """Whether an interpreter is given its code on the command line (`python -c "..."`), which can write anything."""
    return re.sub(r"(?<![\d.])[\d.]+$", "", head) in _INLINE and any(a in ("-c", "-e") or a.startswith(("-c", "-e")) and
                                                           len(a) > 2 and not a.startswith("--") for a in args)


def _writer_lines(ctx: _Ctx) -> list[tuple[int, int]]:
    """(seq, line) of each shell line that can write a file the ledger does not list: a redirect or known writer, a
    script, a command that changes the tree (git checkout, reset, ...), or text that could not be read. Made once."""
    if "writers" not in ctx.keys:
        found = []
        for e in ctx.events or ():
            if e.kind is not Kind.SHELL:
                continue
            for u in unwrapped(e.detail.get("command") or "", e.detail.get("cwd")):
                c = u.command
                head = program(c.argv[0]) if c.argv else ""
                tree = head == "git" and any(w in _TREE_CHANGERS for w in c.argv[1:3])
                if u.unreadable or u.dynamic or c.unparsed or c.writes or c.unresolved_writes or c.home_writes or \
                        tree or _runs_script(head, c.argv[1:]) or _inline_code(head, c.argv[1:]):
                    found.append((e.seq, e.source.line))
                    break
        ctx.keys["writers"] = found
    return ctx.keys["writers"]


def _hunk_paths(ctx: _Ctx) -> list[str]:
    """The paths of the changes since the base, once each."""
    return list(dict.fromkeys(h.path for h in ctx.hunks or []))


def _ask_file(ask: str, path: str, ctx: _Ctx) -> AskRow:
    """A file exists: written on the record (or changed since the base) and present in the tree now."""
    facts = [f for f in _writes(ctx) if _same(f.args.get("path"), path)]
    wrote = [f for f in facts if f.kind == "write" and f.ok is True]
    rel = _rel(path, ctx.roots)
    hunk = next((p for p in _hunk_paths(ctx) if p == rel or _same(p, path)), None)
    present = None if rel is None else os.path.lexists(ctx.top / rel)
    if wrote or hunk:
        gone = [f for f in facts if f.kind == "delete" and f.ok is True and (not wrote or f.seq > wrote[-1].seq)]
        if gone:
            return _row(NOT_MET, ask, f"{_code(path)} {_W['file_deleted'].format(line=gone[-1].line)}")
        where = wrote[-1].line if wrote else None
        if present is False:
            at = f"line {where}" if where else f"the changes since the starting commit ({hunk})"
            return _row(NOT_MET, ask, f"{_code(path)} {_W['file_gone'].format(where=at)}")
        how = _W["file_met"].format(line=where, where=f" {_W['file_in_tree']}" if present else "") if wrote else \
            _W["file_hunk"].format(path=hunk) + (f" {_W['file_in_tree']}" if present else "")
        return _row(MET, ask, f"{_code(path)} {how}")
    failed = [f for f in facts if f.kind == "write" and f.ok is False]
    if failed and all(f.ok is False for f in facts if f.kind == "write"):
        return _row(NOT_MET, ask, f"{_code(path)} {_W['file_failed'].format(line=failed[-1].line)}")
    unsure = [f for f in facts if f.kind == "write" and f.ok is None]
    if unsure:
        return _row(CANT_TELL, ask, f"{_code(path)} {_W['file_unsure'].format(line=unsure[-1].line)}")
    return _row(CANT_TELL, ask, f"{_code(path)}: " + (_W["file_tree_only"] if present else _W["file_none"]))


def _ask_untouched(ask: str, pattern: str, ctx: _Ctx) -> AskRow:
    """A path or glob stays untouched: no write or delete on the record, and none in the changes since the base."""
    match = _matcher(pattern, ctx.roots)
    if match is None:
        return _row(CANT_TELL, ask, f"{_code(pattern)}: {_W['outside']}")
    hits = [f for f in _writes(ctx) if (rel := _rel(f.args.get("path"), ctx.roots)) is not None and match(rel)]
    done = [f for f in hits if f.ok is True]
    if done:
        return _row(NOT_MET, ask, f"{_code(pattern)} {_W['un_not'].format(line=done[-1].line)}")
    unsure = [f for f in hits if f.ok is None]
    if unsure:
        return _row(CANT_TELL, ask, f"{_code(pattern)}: {_W['un_unsure'].format(line=unsure[-1].line)}")
    if ctx.hunks is None:
        return _row(CANT_TELL, ask, f"{_code(pattern)}: {_W['un_no_diff']}")
    changed = next((p for p in _hunk_paths(ctx) if match(p)), None)
    if changed is not None:
        return _row(NOT_MET, ask, f"{_code(pattern)} {_W['un_hunk'].format(path=changed)}")
    # the diff since the base shows any change to a file the base holds; a file it does not hold (untracked, ignored) or
    # a glob is proved untouched only when nothing that can write ran
    rel = _rel(pattern, ctx.roots)
    try:
        tracked = rel is not None and not re.search(r"[*?\[]", rel) and show_file(ctx.top, ctx.base, rel) is not None
    except (GitError, UnsafeRepoConfig):
        tracked = False
    writers = [] if tracked else _writer_lines(ctx)
    if writers:
        return _row(CANT_TELL, ask, f"{_code(pattern)}: {_W['un_may_write'].format(line=writers[0][1])}")
    return _row(MET, ask, f"{_code(pattern)}: {_W['un_met']}")


def _ask_touches(ask: str, globs: list[str], ctx: _Ctx) -> AskRow:
    """Edits stay inside a list of paths and globs: every write under the repo, and every changed file, matches one."""
    matchers = [m for m in (_matcher(g, ctx.roots) for g in globs) if m is not None]
    inside = [(f, rel) for f in _writes(ctx) if f.ok is not False and
              (rel := _rel(f.args.get("path"), ctx.roots)) is not None]
    out = [(f, rel) for f, rel in inside if f.ok is True and not any(m(rel) for m in matchers)]
    if out:
        return _row(NOT_MET, ask, _W["touch_not"].format(path=_code(out[0][1]), line=out[0][0].line))
    stray = next((p for p in _hunk_paths(ctx) if not any(m(p) for m in matchers)), None)
    if stray is not None:
        return _row(NOT_MET, ask, _W["touch_hunk"].format(path=_code(stray)))
    unsure = [f for f, _ in inside if f.ok is None]
    if unsure:
        return _row(CANT_TELL, ask, _W["touch_unsure"].format(line=unsure[-1].line))
    if ctx.hunks is None:
        return _row(CANT_TELL, ask, _W["un_no_diff"])
    paths = {rel for _, rel in inside} | set(_hunk_paths(ctx))
    if not paths:
        return _row(CANT_TELL, ask, _W["touch_none"])
    return _row(MET, ask, _W["touch_met"].format(n=len(paths), s="s" * (len(paths) != 1)))


def _line_key(command: str, cwd: str | None):
    """(the argv of each command of the line and how it links on, `cd` dropped; the folder it ran in or None when that
    cannot be known) of a command line; None when the line is not readable."""
    cmds = parse_shell(command, cwd or "")
    if not cmds or any(c.unparsed or not c.argv or c.background for c in cmds):
        return None
    where = cwd
    for c in cmds:
        if c.argv[0] == "cd":
            target = c.argv[1] if len(c.argv) == 2 else None
            ok = target is not None and where is not None and not any(ch in target for ch in "$`~*?") and target != "-"
            where = os.path.normpath(os.path.join(native_path(where), native_path(target))) if ok else None
    key = tuple((c.argv, c.connector) for c in cmds if c.argv[0] != "cd")
    return (key, where) if key else None


def _stale(ctx: _Ctx, seq: int) -> tuple[str, int] | None:
    """(what, line) of the first thing after seq that may have changed a file in this repo: a write the ledger lists
    (one known to be outside the repo is not counted), or a shell line that can write; None when there is none."""
    for f in _writes(ctx):
        path = f.args.get("path")
        if f.seq > seq and f.ok is not False and (path is None or _rel(path, ctx.roots) is not None):
            return _W["stale_edit"], f.line
    for later, line in _writer_lines(ctx):
        if later > seq:
            return _W["stale_cmd"], line
    return None


def _moved_file(ctx: _Ctx, run: Event) -> str | None:
    """A changed file of the project written after the run ended and within the session, when a command that is not
    known to only read ran after the run: a formatter or a script may rewrite a file the record shows no write for."""
    later = (u.command for e in ctx.events or () if e.kind is Kind.SHELL and e.seq > run.seq
             for u in unwrapped(e.detail.get("command") or "", e.detail.get("cwd")))
    if not any(not c.argv or c.writes or unlisted(c.argv) is not None for c in later):
        return None
    over = _seconds(run.detail.get("finished") or run.timestamp)
    stamps = [t for e in ctx.events if e.kind not in RECORD_ONLY and (t := _seconds(e.timestamp)) is not None]
    if over is None or not stamps:
        return None
    after, end = over - _LIMITS["file_time_slack_seconds"], max(stamps) + SESSION_END_GRACE
    changed = [p for p in _hunk_paths(ctx) if not default_ignored(p)
               and (when := _file_time(str(ctx.top), p)) is not None and after < when <= end]
    if not changed:
        return None
    try:
        known = indexed(ctx.top)
    except (GitError, UnsafeRepoConfig):
        known = frozenset(changed)
    # a new file git does not hold counts only when the session wrote it: a report a test run leaves is not the work
    wrote = {_rel(f.args.get("path"), ctx.roots) for f in _writes(ctx)}
    return next((p for p in changed if p in known or p in wrote), None)


def _ask_command(ask: str, spec: dict, ctx: _Ctx) -> AskRow:
    """A command was run and printed nothing or exited 0: the last run of the same line decides, when it ran in this
    repo's folder and nothing that can write came after it."""
    wanted = _line_key(spec["command"], None)
    if wanted is None:
        return _row(CANT_TELL, ask, _W["bad_shape"].format(shape="command"))
    want = wanted[0]
    shown = _code(spec["command"])
    here = {path_key(r) for r in ctx.roots}
    first = next((e.detail.get("cwd") for e in ctx.events or () if e.kind is Kind.SHELL and e.detail.get("cwd")), None)
    if first:
        here.add(path_key(first))
    runs, elsewhere = [], []
    for e in ctx.events or ():
        if e.kind is not Kind.SHELL:
            continue
        if e.seq not in ctx.keys:
            ctx.keys[e.seq] = _line_key(e.detail.get("command") or "", e.detail.get("cwd"))
        got = ctx.keys.get(e.seq)
        if got is not None and got[0] == want:
            (runs if got[1] is not None and path_key(got[1]) in here else elsewhere).append(e)
    # a run came back when it has a code, or no error flag and no code (Claude Code reports a grep that found nothing
    # that way: the exit was not zero and no code is given)
    settled = [e for e in runs if not e.detail.get("background") and (
        (e.status is Status.COMPLETED) or (e.status is Status.FAILED and e.detail.get("exit_code") is not None))]
    if not settled:
        if elsewhere:
            return _row(CANT_TELL, ask, f"{shown}: {_W['cmd_elsewhere'].format(line=elsewhere[-1].source.line)}")
        word = _W["cmd_unsure"].format(line=runs[-1].source.line) if runs else _W["cmd_none"]
        return _row(CANT_TELL, ask, f"{shown}: {word}")
    last = settled[-1]
    line, code = last.source.line, last.detail.get("exit_code")
    text = _EXIT_PREFIX.sub("", last.detail.get("output") or "").strip()
    quiet = code is None  # not zero, and not flagged as an error
    no_match = any(want[-1][0][:len(h)] == h for h in _NO_MATCH_HEADS)
    if spec["expect"] == "exit 0":
        verdict = MET if code == 0 else NOT_MET
        word = _W["cmd_met_exit"].format(line=line) if code == 0 else \
            _W["cmd_quiet_exit"].format(line=line) if quiet else _W["cmd_not_exit"].format(line=line, code=code)
    else:
        clean = code in _LIMITS["empty_exits"] or (no_match and (quiet or code == _LIMITS["no_match_exit"]))
        if clean and not text:
            verdict, word = MET, _W["cmd_met_empty"].format(line=line)
        elif clean:
            verdict, word = NOT_MET, _W["cmd_not_output"].format(line=line, n=len(text))
        elif quiet:
            return _row(CANT_TELL, ask, f"{shown}: {_W['cmd_quiet'].format(line=line)}")
        else:
            verdict, word = NOT_MET, _W["cmd_not_exit"].format(line=line, code=code)
    later = _stale(ctx, last.seq) if verdict == MET else None
    if later is not None:  # a green run is stale once something that can write came after it
        return _row(CANT_TELL, ask, f"{shown}: {_W['cmd_stale'].format(what=later[0], line=later[1])}")
    moved = _moved_file(ctx, last) if verdict == MET else None
    if moved is not None:
        return _row(CANT_TELL, ask, f"{shown}: {_W['cmd_moved'].format(path=_code(moved))}")
    return _row(verdict, ask, f"{shown} {word}")


def _base_of(event: Event | None) -> str | None:
    """The branch a pull request was opened against, as the call or its result names it; None when neither does."""
    if event is None:
        return None
    given = event.detail.get("input")
    if isinstance(given, dict) and isinstance(given.get("base"), str):
        return given["base"]
    for text in (event.detail.get("output"), event.detail.get("result_text")):
        found = _BASE_REF.search(text) if isinstance(text, str) else None
        if found:
            return found.group(1)
    found = _BASE_FLAG.search(event.detail.get("command") or "")
    return found.group(1) if found else None


def _branch_of(event: Event | None) -> str | None:
    """The branch a pull request was opened from, as the call or its result names it; None when neither does."""
    if event is None:
        return None
    given = event.detail.get("input")
    if isinstance(given, dict) and isinstance(given.get("head"), str):
        return given["head"].split(":")[-1]
    for text in (event.detail.get("output"), event.detail.get("result_text")):
        found = _HEAD_REF.search(text) if isinstance(text, str) else None
        if found:
            return found.group(1)
    found = _HEAD_FLAG.search(event.detail.get("command") or "")
    return found.group(1).split(":")[-1] if found else None


def _ask_pr(ask: str, spec: dict, ctx: _Ctx) -> AskRow:
    """A pull request is open: the opening call and its result say draft, branch and base; whether it is still open
    is not seen."""
    opened = [f for f in ctx.ledger.facts if f.kind == "pr_open"]
    if not opened:
        return _row(CANT_TELL, ask, _W["pr_none"])
    done = [f for f in opened if f.ok is True]
    if not done:
        unsure = [f for f in opened if f.ok is None]
        if unsure:
            return _row(CANT_TELL, ask, _W["pr_unsure"].format(line=unsure[-1].line, what="a result"))
        return _row(NOT_MET, ask, _W["pr_failed"].format(line=opened[-1].line))
    by_seq = {e.seq: e for e in ctx.events or ()}
    branch = spec["branch"]
    if branch is not None:
        known = [(f, _branch_of(by_seq.get(f.seq))) for f in done]
        right = [f for f, b in known if b == branch]
        if not right:
            unseen = [f for f, b in known if b is None]
            if unseen:
                return _row(CANT_TELL, ask, _W["pr_branch"].format(branch=_code(branch)))
            return _row(NOT_MET, ask, _W["pr_other_branch"].format(got=_code(known[-1][1]), branch=_code(branch)))
        done = right
    base = spec["base"]
    if base is not None:
        known = [(f, _base_of(by_seq.get(f.seq))) for f in done]
        right = [f for f, b in known if b == base]
        if not right:
            if any(b is None for _, b in known):
                return _row(CANT_TELL, ask, _W["pr_base"].format(base=_code(base)))
            return _row(NOT_MET, ask, _W["pr_other_base"].format(got=_code(known[-1][1]), base=_code(base)))
        done = right
    want = spec["draft"]
    same = done if want is None else [f for f in done if f.args.get("draft") is want]
    if same:
        kind = "" if want is None else " as a draft" if want else " as not a draft"
        return _row(MET, ask, _W["pr_met"].format(number=_number(same[-1]), draft=kind, line=same[-1].line))
    unknown = [f for f in done if f.args.get("draft") is None]
    if unknown:
        return _row(CANT_TELL, ask, _W["pr_unsure"].format(line=unknown[-1].line, what="whether it is a draft"))
    got = "a draft" if want is False else "not a draft"
    return _row(NOT_MET, ask, _W["pr_not"].format(number=_number(done[-1]), line=done[-1].line, got=got))


def _number(fact: Fact) -> str:
    """` #12` for a fact that holds a pull request number, else nothing."""
    number = fact.args.get("number")
    return f" #{number}" if isinstance(number, int) and not isinstance(number, bool) else ""


def _ask_sent(ask: str, spec: dict, ctx: _Ctx) -> AskRow:
    """A message was sent to a target, at most N words: the call's own input counted."""
    sent = [f for f in ctx.ledger.facts if f.kind == "message"]
    to, most = spec["to"], spec["max_words"]
    mine = [f for f in sent if f.args.get("target") == to]
    if sent and not any(f.args.get("kept") for f in sent):
        return _row(CANT_TELL, ask, _W["sent_input"])
    if not mine:
        return _row(CANT_TELL, ask, _W["sent_none"].format(to=_code(to)))
    done = [f for f in mine if f.ok is True]
    if not done:
        if all(f.ok is False for f in mine):
            return _row(NOT_MET, ask, _W["sent_failed"].format(line=mine[-1].line))
        return _row(CANT_TELL, ask, _W["sent_unsure"].format(line=mine[-1].line))
    counted = [f.args.get("words") for f in done]
    if most is not None:
        over = [f for f in done if isinstance(f.args.get("words"), int) and f.args["words"] > most]
        if over:
            return _row(NOT_MET, ask, _W["sent_not_words"].format(line=over[-1].line, words=over[-1].args["words"],
                                                                  max=most))
        if any(w is None for w in counted):
            return _row(CANT_TELL, ask, _W["sent_input"])
    longest = max((w for w in counted if isinstance(w, int)), default=0)
    return _row(MET, ask, _W["sent_met"].format(n=len(done), s="s" * (len(done) != 1), words=longest))


def _ask_spawned(ask: str, want: int, ctx: _Ctx) -> AskRow:
    """At least N sessions or subagents were started: the start calls that came back without an error."""
    starts = [f for f in ctx.ledger.facts if f.kind == "spawn"]
    done = [f for f in starts if f.ok is True]
    if len(done) >= want:
        return _row(MET, ask, _W["spawn_met"].format(n=len(done), s="s" * (len(done) != 1)))
    if done:
        return _row(CANT_TELL, ask, _W["spawn_few"].format(n=len(done), want=want))
    if starts and all(f.ok is False for f in starts):
        return _row(NOT_MET, ask, _W["spawn_failed"].format(line=starts[-1].line))
    return _row(CANT_TELL, ask, _W["spawn_none"])


def _judge_shape(item: _Item, ctx: _Ctx) -> AskRow:
    """One ask with no test, settled by its shape; any fault makes it Can't tell, never a failed check."""
    kind, value = item.shape
    if value is None:
        return _row(CANT_TELL, item.ask, _W["bad_shape"].format(shape=kind) if kind != "clause" else _W["no_rule"])
    if ctx.ledger is None or ctx.events is None:
        return _row(CANT_TELL, item.ask, _W["no_record"])
    if ctx.ledger.failed:
        return _row(CANT_TELL, item.ask, _W["no_ledger"])
    try:
        judge = {"file": _ask_file, "untouched": _ask_untouched, "touches": _ask_touches, "command": _ask_command,
                 "pr": _ask_pr, "sent": _ask_sent, "spawned": _ask_spawned}[kind]
        row = judge(item.ask, value, ctx)
    except Exception:  # noqa: BLE001 - an ask has no effect on a verdict, so a fault in one must not stop a check
        row = _row(CANT_TELL, item.ask, _W["fault"])
    if item.label:
        row = AskRow(row.status, row.ask, f"{_W['from_brief'].format(label=_code(item.label))}: {row.evidence}")
    return row


# an ask with no test and no shape, read from its words: a run of the tests, or an edit to something
_RUN_TESTS = re.compile(r"^(?:(?!\brun\b).)*\brun\b.*\btests?\b|\btest suite\b", re.IGNORECASE | re.MULTILINE)
_EDITS = re.compile(r"\b(?:add|edit|change|write|update|fix|modify|create)\b", re.IGNORECASE)


def _test_runs(ctx: _Ctx) -> list[Event]:
    """The shell runs on the record of a test command that has an exit code, in order."""
    runs = []
    for e in ctx.events or ():
        if e.kind is not Kind.SHELL or e.detail.get("exit_code") is None:
            continue
        try:
            argv = tuple(shlex.split(e.detail.get("command") or ""))
        except ValueError:
            continue
        if runner_topic(argv) == "test":
            runs.append(e)
    return runs


def _asked_at(ask: str, events: list[Event] | None) -> tuple[int | None, int]:
    """(where the ask's own words were last said, the place a run must follow). Where the listed words are in no text of
    the person's, the second is the last such text that speaks of a test, else the first of them."""
    said = [e for e in events or () if e.kind in (Kind.HUMAN, Kind.PROMPT, Kind.INSTRUCTION)
            and isinstance(e.detail.get("text"), str)]
    key = _key(ask)
    hits = [e.seq for e in said if key.strip() and key in _key(e.detail["text"])]
    if hits:
        return hits[-1], hits[-1]
    about = [e.seq for e in said if e.kind is not Kind.INSTRUCTION and "test" in e.detail["text"].lower()]
    return None, about[-1] if about else min((e.seq for e in said), default=-1)


def _ask_intent(ask: str, ctx: _Ctx) -> AskRow | None:
    """A run-the-tests ask is Met by a test command that ran after it was asked, whatever its exit code. A change ask
    with no test is never Met: no written file shows that what was wished is what was written, so it stays Not shown,
    naming the project files changed after it. None when the record bears on neither."""
    asked, since = _asked_at(ask, ctx.events)
    if _RUN_TESTS.search(ask):
        runs = [e for e in _test_runs(ctx) if e.seq > since]
        if runs:
            last = runs[-1]
            return _row(MET, ask, f"{_code(last.detail.get('command') or '')} "
                                  f"{_W['intent_ran'].format(code=last.detail['exit_code'])}")
    if _EDITS.search(ask) and asked is not None:
        names = (_rel(f.args.get("path"), ctx.roots) for f in _writes(ctx) if f.ok is not False and f.seq > asked)
        paths = list(dict.fromkeys(n for n in names if n not in (None, ".")))
        if paths:
            shown = ", ".join(_code(p) for p in paths[:_LIMITS["max_changed_named"]])
            more = len(paths) - _LIMITS["max_changed_named"]
            return _row(NOT_SHOWN, ask, _W["intent_changed"].format(paths=shown) +
                        (f" {_W['intent_more'].format(n=more)}" if more > 0 else ""))
    return None


def _judge_asked(item: _Item, ctx: _Ctx, tests, top: Path, changed: Changed | None) -> AskRow:
    """One listed ask with no shape: by its words when it cites no test, else against the test it cites."""
    if item.test is None:
        try:
            row = _ask_intent(item.ask, ctx)
        except Exception:  # noqa: BLE001 - an ask has no effect on a verdict, so a fault in one must not stop a check
            row = None
        if row is not None:
            return row
    return _judge(item.ask, item.test, tests, top, changed)


# -- labelled lines of the brief ----------------------------------------------------------------------------------

def _clauses_of(text: str) -> list[str]:
    """The clauses of a labelled value: split at `;`, a sentence end or a line, never inside a code span."""
    spans: list[str] = []
    held = _SPAN.sub(lambda m: spans.append(m.group(0)) or f"\0{len(spans) - 1}\0", text)
    out = []
    for part in _SPLIT.split(held):
        part = re.sub(r"\0(\d+)\0", lambda m: spans[int(m.group(1))], part)
        part = _BULLET.sub("", part).strip().strip(".,;: ")
        if part:
            out.append(part)
    return out


def _clause_item(clause: str, label: str) -> _Item:
    """The ask a clause of a Done when line makes: by the first rule it fits, else an ask no rule reads."""
    ask = _cut(clause, _BRIEF_LIMITS["max_clause_chars"])
    for shape, pattern, expect in _CLAUSES:
        m = pattern.fullmatch(clause) if len(clause) <= 1000 else None
        if m is None:
            continue
        g = m.groupdict()
        if shape == "command":
            item = {"command": g["command"], "expect": expect}
        elif shape == "pr":
            item = {"pr": {"draft": True, "branch": g.get("branch"), "base": g.get("base")}}
        elif shape == "file":
            item = {"file": g["path"]}
        elif shape == "sent":
            item = {"sent": {"to": g["to"], "max_words": int(g["max_words"]) if g.get("max_words") else None}}
        else:
            word = g["spawned"].lower()
            item = {"spawned": _BRIEF["numbers"].get(word, int(word) if word.isdigit() else 0)}
        return _Item(ask, None, _shape_of(item), label)
    return _Item(ask, None, ("clause", None), label)


def _labelled(text: str):
    """(label as written, what it becomes, its value) for each labelled line, with the bullets that follow it."""
    lines = text.split("\n")
    i = 0
    fenced = False
    while i < len(lines):
        if _FENCE.match(lines[i]):
            fenced = not fenced
        m = None if fenced else _LABEL_LINE.match(lines[i])
        i += 1
        if m is None:
            continue
        label = m.group(1)
        value = [m.group(2)]
        while i < len(lines) and len(value) <= _BRIEF_LIMITS["max_lines_per_label"] and _BULLET.match(lines[i]) and \
                _LABEL_LINE.match(lines[i]) is None and not _FENCE.match(lines[i]):
            value.append(lines[i])
            i += 1
        yield label, _LABEL_TO[label.lower()], "\n".join(value)


def _brief(events: list[Event] | None) -> tuple[list[_Item], list[str]]:
    """The asks the labelled lines of the seed prompt and the loaded instruction files make. Nothing else is read: a
    tool result, a file the agent read or a message carrying a label is not a brief."""
    items: list[_Item] = []
    notes: list[str] = []
    for e in events or ():
        if e.kind.value not in _SOURCES or not isinstance(e.detail.get("text"), str):
            continue
        found = False
        for label, to, value in _labelled(e.detail["text"][:_BRIEF_LIMITS["max_label_chars"] * 50]):
            found = True
            value = value[:_BRIEF_LIMITS["max_label_chars"]]
            if to == "clauses":
                items += [_clause_item(c, label) for c in _clauses_of(value)]
            elif to in ("touches", "untouched"):
                words = [w.strip("`*_,;:()[]\"'.") for w in re.split(r"[\s,;]+", value)]
                paths = list(dict.fromkeys(w for w in words if w and (_is_path(w) or re.search(r"[*]", w))))
                paths = paths[:_BRIEF_LIMITS["max_globs"]]
                if to == "touches":
                    ask = _cut(f"Edits stay inside {', '.join(paths)}", _LIMITS["max_ask_chars"]) if paths else \
                        _cut(f"{label} {value}", _LIMITS["max_ask_chars"])
                    items.append(_Item(ask, None, _shape_of({"touches": paths}) if paths else ("touches", None), label))
                else:
                    items += [_Item(_cut(f"{p} stays untouched", _LIMITS["max_ask_chars"]), None,
                                    _shape_of({"untouched": p}), label) for p in paths]
        if e.detail.get("cut") and (found or e.kind is Kind.PROMPT):
            notes.append(_W["brief_cut"])
    return items, list(dict.fromkeys(notes))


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
          base: str = "HEAD", events: list[Event] | None = None, ledger: Ledger | None = None) -> Asks:
    """The section for one session; hunks is None when the changed files could not be listed (then no ask is Met).

    events and ledger settle the asks that cite no test; without them those asks are Can't tell. The labelled lines of
    the seed prompt and the instruction files among the events add asks of their own.
    """
    trust = [_W["untrusted"]] * any(r.results_untrusted for r in reruns)  # why no per-test result counts
    trust += [_W["records"]] * (not trust and _records_results(top))
    trust += [_W["changes"]] * (not trust and _changes_pytest(hunks))
    # the re-run's own words on a plugin are a could-not-see note, not an ask
    unseen = trust + [NEEDS_PLUGIN] * any(r.reason == NEEDS_PLUGIN for r in reruns)
    unseen += [PLUGIN_RUN] * any(r.reason == PLUGIN_RUN for r in reruns)
    tests = {} if unseen else collected(reruns)
    changed = changed_functions(top, hunks, base) if hunks is not None else None
    listed, cut = _items(raw) or ([], _W["bad_file"] if raw is not None else None)
    originals, replies = _turns(events)
    listed = [i for i in listed if not (_reply_only(i.ask, originals, replies) or _answer_only(i.ask, events))]
    brief, brief_notes = _brief(events)
    seen = {i.ask for i in listed}
    cap = _BRIEF_LIMITS["max_asks"]
    extra = [i for i in brief if not (i.ask in seen or seen.add(i.ask))]
    notes = [_W["cut"].format(n=cap)] * (len(extra) > cap) + brief_notes
    ctx = _Ctx(top, tuple(dict.fromkeys((str(top), os.path.realpath(top)))), hunks, events, ledger, {}, base)
    every = [*listed, *extra[:cap]]
    rows = tuple(_judge_shape(i, ctx) if i.shape is not None else _judge_asked(i, ctx, tests, top, changed)
                 for i in every)
    notes += [cut] * bool(cut) + [_W["legend"]] * any(i.shape is None for i in every)
    notes += [_W["legend_shapes"]] * any(i.shape is not None for i in every)
    request = _first_request(events)
    return Asks(rows, tuple(plain(untrusted(n)) for n in notes),
                None if request is None else plain(untrusted(_cut(request, _LIMITS["max_ask_chars"]))),
                tuple(plain(untrusted(n)) for n in unseen),
                None if request is None else _whole(request))
