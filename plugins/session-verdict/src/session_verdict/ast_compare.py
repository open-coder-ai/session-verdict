"""Run alone by attribution: read pairs of Python sources as JSON on stdin and print one verdict per pair as JSON."""
import ast
import io
import json
import os
import re
import signal
import sys
import threading
import time
import tokenize

_BOM = chr(0xFEFF)


_COOKIE = re.compile(r"^[ \t\f]*#.*?coding[:=][ \t]*[-\w.]+")


def _norm(text: str) -> str:
    """A comment without trailing space and with one space after its #, except the #! #: ## #' forms, kept as written."""
    text = text.rstrip()
    if text[1:2] in ("!", ":", "#", "'") or len(text) == 1:
        return text
    return "# " + text[1:].lstrip()


def _anchors(tree: ast.AST, size: int) -> tuple[list[int], list[int], list[int], int]:
    """Per line: the innermost statement, the innermost statement with no child statement, the next statement; then END."""
    stmts = [n for n in ast.walk(tree) if isinstance(n, ast.stmt)]
    inner, leaf, nxt = [-1] * (size + 2), [-1] * (size + 2), [len(stmts)] * (size + 3)
    first = {}
    for i, node in enumerate(stmts):
        end = min(node.end_lineno or node.lineno, size + 1)
        has_child = any(isinstance(c, ast.stmt) for c in ast.iter_child_nodes(node))
        for line in range(node.lineno, end + 1):
            inner[line] = i
            if not has_child:
                leaf[line] = i
        first.setdefault(node.lineno, i)
    for line in range(size + 1, -1, -1):
        nxt[line] = first.get(line + 1, nxt[line + 1])
    return inner, leaf, nxt, len(stmts)


_SKIP = frozenset({tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING,
                   tokenize.ENDMARKER})
_LOOSE_OPS = frozenset("(),")
_OPEN, _CLOSE = frozenset("([{"), frozenset(")]}")


def comments(text: str, tree: ast.AST) -> tuple[list[tuple], list[tuple]]:
    """Each comment as (anchor, kind, text) on a statement, and as (kind, token index, block level) on the token stream."""
    lines = text.count("\n") + 1
    inner, leaf, nxt, _ = _anchors(tree, lines)
    loose, strict = [], []
    seen, depth, stack = 0, 0, [0]
    toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    rows: dict[int, list] = {}
    for tok in toks:
        if tok.type not in _SKIP:
            rows.setdefault(tok.start[0], []).append(tok.string)
    for tok in toks:
        if tok.type == tokenize.INDENT:
            stack.append(tok.end[1])
        elif tok.type == tokenize.DEDENT:
            if len(stack) > 1:
                stack.pop()
        elif tok.type != tokenize.COMMENT:
            if tok.type not in _SKIP and not (tok.type == tokenize.OP and tok.string in _LOOSE_OPS):
                seen += 1
            if tok.type == tokenize.OP:
                depth += tok.string in _OPEN
                depth -= (tok.string in _CLOSE) and depth > 0
        else:
            row, own = tok.start[0], not tok.line[: tok.start[1]].strip()
            if (row == 1 and tok.string.startswith("#!")) or (own and row <= 2 and _COOKIE.match(tok.line)):
                loose.append(("exact", row, tok.string.rstrip()))
                strict.append(("exact",))
                continue
            at = (leaf if own else inner)[row] if row <= lines + 1 else -1
            loose.append((at if at >= 0 else nxt[min(row, lines + 1)], "own" if own else "trail", _norm(tok.string)))
            level = (len(stack) if depth else sum(c <= tok.start[1] for c in stack)) - 1
            strict.append(("own", seen, level) if own else ("trail", seen, 0, tuple(rows.get(row, ()))))
    return loose, strict


class _Late(Exception):
    """Raised by the alarm when one pair has used its time."""


def _parse(text: str) -> ast.AST | None:
    """The tree of text, or None when it does not parse."""
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def judge(before: str, after: str) -> str:
    """same when one ast.dump and each comment keeps its statement and token place; skip when a comment moved only among tokens or neither side parses."""
    if before.startswith(_BOM) != after.startswith(_BOM):
        return "differ"
    before, after = before.removeprefix(_BOM), after.removeprefix(_BOM)
    try:
        tree_b, tree_a = _parse(before), _parse(after)
        if tree_b is None and tree_a is None:
            return "skip"
        if tree_b is None or tree_a is None or ast.dump(tree_b) != ast.dump(tree_a):
            return "differ"
        (loose_b, strict_b), (loose_a, strict_a) = comments(before, tree_b), comments(after, tree_a)
        if loose_b != loose_a:
            return "differ"
        return "same" if strict_b == strict_a else "skip"
    except (RecursionError, MemoryError, _Late):
        return "skip"
    except (SyntaxError, ValueError, tokenize.TokenError):
        return "differ"


_RAISES = frozenset({"raises", "warns", "deprecated_call", "assertRaises", "assertWarns", "assertRaisesRegex",
                     "assertWarnsRegex"})
_SKIPS = frozenset({"skip", "xfail", "skipTest", "importorskip"})
_OFF_MARKS = frozenset({"skip", "skipif", "xfail", "skipIf", "skipUnless", "expectedFailure", "patch"})
_SWALLOWED = frozenset({"AssertionError", "Exception", "BaseException"})
_MAX_DEPTH = 6
_MAX_CASES = 100000  # a literal list that long is read as one that cannot be counted


def _name(node: ast.AST) -> str:
    """The dotted name of a Name or Attribute chain (a call is read through to its function), "" for anything else."""
    if isinstance(node, ast.Call):
        return _name(node.func)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _name(node.value)
        return f"{head}.{node.attr}" if head else node.attr
    return ""


def _last(node: ast.AST) -> str:
    """The last part of a dotted name."""
    return _name(node).rsplit(".", 1)[-1]


def _true_constant(node: ast.AST) -> bool:
    """A constant, or a non-empty tuple, list, set or dict, that is always true."""
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return bool(node.elts)
    return isinstance(node, ast.Dict) and bool(node.keys)


def _trivial(test: ast.expr) -> bool:
    """A check that cannot fail: an always-true constant or non-empty tuple (a tuple is always true), an `or` with an
    always-true operand, an `and` of such, or a comparison of an expression with itself."""
    if _true_constant(test):
        return True
    if isinstance(test, ast.BoolOp):
        parts = [_trivial(v) for v in test.values]
        return any(parts) if isinstance(test.op, ast.Or) else all(parts)
    same_ops = (ast.Eq, ast.Is, ast.LtE, ast.GtE)
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], same_ops):
        return ast.dump(test.left) == ast.dump(test.comparators[0]) and not any(
            isinstance(n, (ast.Await, ast.Yield, ast.NamedExpr)) for n in ast.walk(test))
    return False


def _assert_checks(test: ast.expr) -> int:
    """The checks one assert makes: none when it cannot fail, one per operand of an `and`, one per pair of a comparison
    of two literal tuples or lists of the same length (a folded assert), else one."""
    if _trivial(test):
        return 0
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return sum(_assert_checks(v) for v in test.values)
    if (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
            and isinstance(test.left, (ast.Tuple, ast.List)) and isinstance(test.comparators[0], type(test.left))
            and len(test.left.elts) == len(test.comparators[0].elts) > 1):
        return len(test.left.elts)
    return 1


def _call_check(node: ast.Call) -> int:
    """1 when a call is a check: assert* and fail(), or `raises`/`warns` in call form (a callable is passed), unless
    it is one that cannot fail (assertTrue(True), assertEqual(x, x))."""
    func = node.func
    attr = func.attr if isinstance(func, ast.Attribute) else ""
    if attr.startswith("assert") or attr == "fail":
        if attr == "assertTrue" and node.args and _true_constant(node.args[0]):
            return 0
        if attr in ("assertEqual", "assertIs", "assertAlmostEqual", "assertEquals") and len(node.args) >= 2 \
                and ast.dump(node.args[0]) == ast.dump(node.args[1]):
            return 0
        return 1
    named_callable = any(k.arg in ("func", "callable_obj") for k in node.keywords)
    if _last(func) in _RAISES and (len(node.args) >= 2 or named_callable):
        return 1
    return 0


def _huge(node: ast.expr) -> bool:
    """A numeric constant of 1 or more, as the tolerance of approx(): it lets any value of that size pass."""
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and abs(node.value) >= 1


def _is_skip_call(node: ast.AST) -> bool:
    """A call that ends the test as skipped or expected to fail."""
    return isinstance(node, ast.Call) and _last(node.func) in _SKIPS


def _swallows(handler: ast.ExceptHandler) -> bool:
    """An except clause that catches AssertionError or something wider and neither re-raises nor fails."""
    kind = handler.type
    names = {"*"} if kind is None else {n.id for n in ast.walk(kind) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(kind) if isinstance(n, ast.Attribute)}
    if kind is not None and not names & _SWALLOWED:
        return False
    return not any(isinstance(n, ast.Raise) or (isinstance(n, ast.Call) and _last(n.func) == "fail")
                   for stmt in handler.body for n in ast.walk(stmt))


def _suppresses(item: ast.withitem) -> bool:
    """`with contextlib.suppress(AssertionError / Exception)`."""
    call = item.context_expr
    if not (isinstance(call, ast.Call) and _last(call.func) == "suppress"):
        return False
    return any(isinstance(a, (ast.Name, ast.Attribute)) and _last(a) in _SWALLOWED for a in call.args) or not call.args


class _Counter:
    """The checks a test function makes that can run and can fail, and where it can end early.

    A check is an assert that can fail, an assert* or fail() call, a raises or warns block or call, and the checks of a
    function in the same module (or a nested one, or a method of the same class) the test calls. Not counted: what
    follows an unconditional return, raise or skip, a branch that never runs (`if False:`), a try body whose handler
    swallows AssertionError, and a nested function that is never called."""

    def __init__(self, helpers: dict, memo: dict | None = None, active: frozenset = frozenset()) -> None:
        self.helpers = helpers
        self.memo: dict[str, tuple[int, int]] = {} if memo is None else memo  # helper name -> (checks, loose approx)
        self.active = active  # the helpers being read now: a call back into one counts nothing
        self.last_check = -1  # the last line of a check that can run
        self.exit_lines: list[int] = []
        self.loose = 0
        self.count = 0

    def run(self, func) -> "_Counter":
        local = {n.name: n for n in func.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.helpers = {**self.helpers, **local}
        self.block(func.body)
        return self

    def add(self, node: ast.AST, n: int = 1) -> None:
        self.count += n
        if n:
            self.last_check = max(self.last_check, getattr(node, "lineno", 0))

    def helper_of(self, call: ast.Call):
        func = call.func
        if isinstance(func, ast.Name):
            return self.helpers.get(func.id)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in ("self", "cls"):
            return self.helpers.get("self." + func.attr)
        return None

    def calls(self, node: ast.AST) -> None:
        """The checks in the expressions of one statement (not in its nested statements)."""
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                self.add(sub, _call_check(sub))
                if _is_skip_call(sub):
                    self.exit_lines.append(sub.lineno)
                if _last(sub.func) == "approx":
                    self.loose += any(k.arg in ("abs", "rel") and _huge(k.value) for k in sub.keywords)
                target = self.helper_of(sub)
                if target is not None and target.name not in self.active and len(self.active) < _MAX_DEPTH:
                    key = f"{id(target)}"
                    if key not in self.memo:
                        inner = _Counter(self.helpers, self.memo, self.active | {target.name})
                        inner.block(target.body)
                        self.memo[key] = (inner.count, inner.loose)
                    self.add(sub, self.memo[key][0])
                    self.loose += self.memo[key][1]

    def block(self, body: list) -> None:
        for stmt in body:
            self.stmt(stmt)
            if self.ends(stmt):
                break

    def ends(self, stmt: ast.stmt) -> bool:
        """A statement after which the rest of its block cannot run."""
        return isinstance(stmt, (ast.Return, ast.Raise)) or (isinstance(stmt, ast.Expr) and _is_skip_call(stmt.value)
                                                              and _last(stmt.value.func) != "importorskip")

    def stmt(self, node: ast.stmt) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(node, (ast.Return, ast.Raise)):
            self.exit_lines.append(node.lineno)
        if isinstance(node, ast.Assert):
            self.add(node, _assert_checks(node.test))
            self.calls(node.test)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            swallowed = guard = False
            for item in node.items:
                name = _last(item.context_expr.func) if isinstance(item.context_expr, ast.Call) else ""
                if name in _RAISES:
                    self.add(item.context_expr)
                    guard = True
                    for arg in (*item.context_expr.args, *(k.value for k in item.context_expr.keywords)):
                        self.calls(arg)
                else:
                    self.calls(item.context_expr)
                swallowed = swallowed or _suppresses(item)
            if guard:  # a raise inside `with raises` is the check itself, not a way out of the test
                kept, self.exit_lines = self.exit_lines, []
                self.block(node.body)
                self.exit_lines = kept
            elif not swallowed:
                self.block(node.body)
            return
        if isinstance(node, ast.If):
            self.calls(node.test)
            const = node.test.value if isinstance(node.test, ast.Constant) else None
            if not (isinstance(node.test, ast.Constant) and not const):
                self.block(node.body)
            if not (isinstance(node.test, ast.Constant) and const):
                self.block(node.orelse)
            return
        if isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
            if not any(_swallows(h) for h in node.handlers):
                self.block(node.body)
                self.block(node.orelse)
            for handler in node.handlers:
                self.block(handler.body)
            self.block(node.finalbody)
            return
        bodies = [getattr(node, f, None) for f in ("body", "orelse", "finalbody")]
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            self.calls(node.iter if hasattr(node, "iter") else node.test)
            if isinstance(node, ast.While) and isinstance(node.test, ast.Constant) and not node.test.value:
                return
            for body in bodies:
                self.block(body or [])
            return
        if isinstance(node, ast.Match):
            self.calls(node.subject)
            for case in node.cases:
                self.block(case.body)
            return
        if any(b for b in bodies):
            for b in bodies:
                self.block(b or [])
            return
        self.calls(node)


def _off_marks(nodes: list[ast.expr]) -> list[str]:
    """The decorators or marks among nodes that turn a test off or replace what it calls: skip, skipif, xfail, the
    unittest skips and expectedFailure, and any patch."""
    out = []
    for node in nodes:
        parts = _name(node).split(".")
        if parts[-1] in _OFF_MARKS or "patch" in parts:
            out.append(ast.dump(node))
    return sorted(out)


def _mark_nodes(value: ast.expr) -> list[ast.expr]:
    """The marks of a `pytestmark` value: one, or a list of them."""
    return list(value.elts) if isinstance(value, (ast.List, ast.Tuple)) else [value]


def _literal_cases(node: ast.expr, consts: dict, depth: int = 0):
    """The elements (as dumps) of a literal sequence of cases, following a module-level name, a `+` and a `* n`; None
    when it is not one."""
    if depth > _MAX_DEPTH:
        return None
    if isinstance(node, ast.Name) and node.id in consts:
        return _literal_cases(consts[node.id], consts, depth + 1)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return None if any(isinstance(e, ast.Starred) for e in node.elts) else [ast.dump(e) for e in node.elts]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal_cases(node.left, consts, depth + 1), _literal_cases(node.right, consts, depth + 1)
        return None if left is None or right is None or len(left) + len(right) > _MAX_CASES else left + right
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        for seq, num in ((node.left, node.right), (node.right, node.left)):
            items = _literal_cases(seq, consts, depth + 1)
            if items is not None and isinstance(num, ast.Constant) and isinstance(num.value, int) \
                    and 0 <= num.value and len(items) * num.value <= _MAX_CASES:
                return items * num.value
    return None


def _cases(args: list[ast.expr], keywords: list[ast.keyword], consts: dict):
    """How a parametrize or fixture-params list reads: the number of different literal cases, else a dump of the list
    expression (resolved through a module-level name) so that a changed one can be told from a same one."""
    node = next((k.value for k in keywords if k.arg in ("argvalues", "params")), args[1] if len(args) > 1 else None)
    if node is None:
        return "none"
    items = _literal_cases(node, consts)
    if items is not None:
        return len(set(items))
    while isinstance(node, ast.Name) and node.id in consts:
        node = consts[node.id]
    return ast.dump(node)


def _params(decorators: list[ast.expr], consts: dict) -> list:
    """One entry per parametrize decorator, in order."""
    return [_cases(d.args, d.keywords, consts) for d in decorators
            if isinstance(d, ast.Call) and _last(d.func) == "parametrize"]


def _body_id(func) -> str:
    """A short id of a function's body (its code, not its name, decorators, comments or layout)."""
    import hashlib
    return hashlib.sha1("".join(ast.dump(s) for s in func.body).encode("utf-8", "replace")).hexdigest()[:16]


def _module(tree: ast.Module) -> tuple[dict, dict]:
    """The module's single-assignment constants and its functions by name."""
    consts, funcs = {}, {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            consts[node.targets[0].id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            consts[node.target.id] = node.value
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[node.name] = node
    return consts, funcs


def _imports(tree: ast.Module) -> set[str]:
    """The names a module's top level imports."""
    found = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            found.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.update(a.asname or a.name for a in node.names)
    return found


def _file_facts(tree: ast.Module, consts: dict) -> dict:
    """What a test file does at import: assignments to an attribute of an imported name, a module-level skip, how many
    different cases each module-level list holds, and the params of its fixtures."""
    known = _imports(tree)
    patches = skips = 0
    marks: list[str] = []
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(
            node, (ast.AugAssign, ast.AnnAssign)) else []
        for t in targets:
            base = t
            while isinstance(base, (ast.Attribute, ast.Subscript)):
                base = base.value
            patches += isinstance(t, (ast.Attribute, ast.Subscript)) and isinstance(base, ast.Name) and base.id in known
        if isinstance(node, ast.Expr) and any(_is_skip_call(n) for n in ast.walk(node.value)):
            skips += 1
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            marks += _off_marks(_mark_nodes(node.value))
    lists = {}
    for name, value in consts.items():
        items = _literal_cases(value, consts)
        if items is not None:
            lists[name] = len(set(items))
    fixtures = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                if isinstance(d, ast.Call) and _last(d.func) == "fixture" and any(
                        k.arg == "params" for k in d.keywords):
                    fixtures[node.name] = _cases([], d.keywords, consts)
    return {"patches": patches, "skips": skips, "marks": marks, "lists": lists, "fixtures": fixtures}


def _tests(text: str) -> dict | None:
    """The test functions of a text (test*, at the top or in a class) by qualified name, each with its reachable
    checks, its early exits that precede a check, its off marks, its parametrize cases, its loose approx tolerances and
    an id of its body; and the file's own facts. None when the text does not parse."""
    tree = _parse(text.removeprefix(_BOM))
    if tree is None:
        return None
    consts, funcs = _module(tree)
    file_marks = _file_facts(tree, consts)
    found: dict[str, dict] = {}
    memo: dict[str, tuple[int, int]] = {}

    def visit(body, prefix: str, helpers: dict, above: list[ast.expr]) -> None:
        methods = {"self." + n.name: n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                counter = _Counter({**helpers, **methods}, memo).run(node)
                exits = sum(1 for e in counter.exit_lines if e < counter.last_check)
                decorators = [*above, *node.decorator_list]
                found[prefix + node.name] = {
                    "checks": counter.count, "exits": exits, "loose": counter.loose,
                    "off": _off_marks(decorators) + file_marks["marks"], "params": _params(decorators, consts),
                    "body": _body_id(node)}
            elif isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.", helpers, [*above, *node.decorator_list])

    visit(tree.body, "", funcs, [])
    return {"tests": found, "file": {k: v for k, v in file_marks.items() if k != "marks"}}


def count_tests(before: str, after: str) -> str:
    """The tests of both texts as JSON, `{"old": <side>, "new": <side>}`, where a side is what _tests() gives or "bad"
    for a text that does not parse; `skip` when either side is too deep to read or the pair ran out of time (the
    caller then does not know what the file holds, and says so)."""
    try:
        out = {"old": _tests(before), "new": _tests(after)}
    except (RecursionError, MemoryError, _Late):
        return "skip"
    except (SyntaxError, ValueError):
        return "skip"
    return json.dumps({k: (v if v is not None else "bad") for k, v in out.items()}, sort_keys=True)


def _plain_assign(node: ast.stmt) -> bool:
    """An assignment of a name (not pytest_plugins) to a constant or a literal list, tuple, set or dict of them."""
    if not isinstance(node, (ast.Assign, ast.AnnAssign)) or getattr(node, "value", None) is None:
        return False
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    if not all(isinstance(t, ast.Name) and t.id != "pytest_plugins" for t in targets):
        return False
    literal = (ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.Load)
    return all(isinstance(n, literal) for n in ast.walk(node.value))


def _conftest_items(text: str) -> list[str] | None:
    """What a conftest does for pytest or at import, as dumps, in order: a `pytest_*` function, a function decorated
    with hookimpl or hookspec, an autouse fixture, `pytest_plugins`, and any module-level statement that is not an
    import, a docstring, a def or class that is none of those, or a plain assignment of a constant. None when the text
    does not parse."""
    tree = _parse(text.removeprefix(_BOM))
    if tree is None:
        return None
    items = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            hooks = [d for d in node.decorator_list if _last(d) in ("hookimpl", "hookspec")]
            autouse = [d for d in node.decorator_list if isinstance(d, ast.Call) and any(
                k.arg == "autouse" and not (isinstance(k.value, ast.Constant) and not k.value.value)
                for k in d.keywords)]
            if node.name.startswith("pytest_") or hooks or autouse:
                items.append(ast.dump(node))
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if not _plain_assign(node):
            items.append(ast.dump(node))
    return items


def count_conftest(before: str, after: str) -> str:
    """`new` when the conftest gained or changed a hook, an autouse fixture or module-level code (see _conftest_items),
    `same` when it did not, `bad` when the new text does not parse; `skip` when it could not be read."""
    try:
        old, new = _conftest_items(before), _conftest_items(after)
    except (RecursionError, MemoryError, _Late, SyntaxError, ValueError):
        return "skip"
    if new is None:
        return "bad"
    left = list(old or [])
    for item in new:
        if item in left:
            left.remove(item)
        else:
            return "new"
    return "same"


def _answer(entry: list) -> str:
    """The child's answer for one request: [before, after] is a comparison of two sources, ["tests", before, after] a
    reading of the tests in them, ["conftest", before, after] a reading of a conftest's hooks."""
    if len(entry) == 3 and entry[0] == "tests":
        return count_tests(entry[1], entry[2])
    if len(entry) == 3 and entry[0] == "conftest":
        return count_conftest(entry[1], entry[2])
    return judge(*entry)


def _alarm(_signum, _frame) -> None:
    """Stop the pair being judged."""
    raise _Late


_GRACE = 1.0  # seconds a pair that was told to stop may take before the child ends itself


class _Watch:
    """The per-pair budget where there is no SIGALRM (Windows): a thread that raises _Late in the judging thread when
    the budget is spent, and ends the whole child when that thread does not stop within the grace (it is inside one
    long C call, which no exception can reach). The parent reads a child that ends so as not compared, never as same."""

    def __init__(self, seconds: float) -> None:
        import ctypes  # the async exception is the only way to stop a Python loop from another thread
        self._raise = ctypes.pythonapi.PyThreadState_SetAsyncExc
        self._py_object = ctypes.py_object  # no argtypes: None is then a NULL, which clears
        self._target = ctypes.c_ulong(threading.get_ident())
        self._lock, self._over, self._fired = threading.Lock(), threading.Event(), False
        self._seconds = seconds
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        if self._over.wait(self._seconds):
            return
        with self._lock:
            if self._over.is_set():
                return
            self._fired = True
            self._raise(self._target, self._py_object(_Late))
        if not self._over.wait(_GRACE):
            sys.stderr.write("ast_compare: a pair did not stop in time\n")
            sys.stderr.flush()
            os._exit(70)

    def stop(self) -> None:
        """The pair is done: no more raising, and a _Late that was raised and not yet seen is taken back."""
        with self._lock:
            self._over.set()
            if self._fired:
                self._raise(self._target, None)


def _limit_memory(nbytes: int) -> None:
    """Windows: cap this process's memory with a job object, or end the child (it never runs unlimited)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("winfs_for_compare", os.path.join(os.path.dirname(__file__), "winfs.py"))
    winfs = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = winfs
    try:
        spec.loader.exec_module(winfs)
        winfs.limit_own_memory(nbytes)
    except OSError as exc:
        sys.stderr.write(f"ast_compare: could not limit memory to {nbytes} bytes: {exc}\n")
        sys.exit(71)


def _judge_timed(entry: list, seconds: float) -> str:
    """_answer() under a _Watch."""
    watch = _Watch(seconds)
    try:
        try:
            return _answer(entry)
        finally:
            watch.stop()
    except _Late:
        watch.stop()
        return "skip"


def main() -> None:
    """Print the JSON list of judge answers for the JSON list of [before, after] pairs on stdin.

    argv: seconds per pair, seconds in all, and (Windows only) the memory cap in bytes. The budget is SIGALRM where
    there is one and a timer thread where there is not; with a budget and neither, the child ends with an error."""
    pair_s, total_s = (float(x) for x in sys.argv[1:3]) if len(sys.argv) > 2 else (0.0, 0.0)
    if len(sys.argv) > 3:
        _limit_memory(int(sys.argv[3]))
    timed = pair_s > 0
    alarm = timed and hasattr(signal, "setitimer")
    if timed and not alarm and not hasattr(__import__("ctypes"), "pythonapi"):
        sys.stderr.write("ast_compare: no way to limit the time of a pair here\n")
        sys.exit(72)
    if alarm:
        signal.signal(signal.SIGALRM, _alarm)
    started, answers = time.monotonic(), []
    for entry in json.loads(sys.stdin.read()):
        left = total_s - (time.monotonic() - started) if timed else 1.0
        if left <= 0:
            answers.append("skip")
            continue
        if not alarm:
            answers.append(_judge_timed(entry, min(pair_s, left)) if timed else _answer(entry))
            continue
        signal.setitimer(signal.ITIMER_REAL, min(pair_s, left))
        try:
            answers.append(_answer(entry))
        except _Late:
            answers.append("skip")
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    print(json.dumps(answers))


if __name__ == "__main__":
    main()
