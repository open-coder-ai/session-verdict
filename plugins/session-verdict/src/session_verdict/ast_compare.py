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


_CONST_NODES = (ast.Constant, ast.UnaryOp, ast.Not, ast.BoolOp, ast.And, ast.Or, ast.Compare, ast.Tuple, ast.List,
                ast.Load, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot, ast.In, ast.NotIn)


def _truth(test: ast.expr) -> bool | None:
    """Whether a condition made only of constants is true or false (`if False`, `if not True`, `if 0 > 1`); None when
    it holds a name, a call or any arithmetic, and so cannot be told from the code alone."""
    if not all(isinstance(n, _CONST_NODES) for n in ast.walk(test)):
        return None
    try:
        return bool(eval(compile(ast.Expression(test), "<cond>", "eval"), {"__builtins__": {}}))
    except Exception:  # noqa: BLE001
        return None


def _empty_iter(node: ast.expr) -> bool:
    """A loop over something that holds nothing: [], (), {}, set(), "", range(0)."""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return not node.elts
    if isinstance(node, ast.Dict):
        return not node.keys
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, bytes)) and not node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        if node.func.id in ("set", "list", "tuple", "dict", "frozenset") and not node.args:
            return True
        if node.func.id == "range" and node.args and all(isinstance(a, ast.Constant) for a in node.args):
            try:
                return not range(*[a.value for a in node.args])
            except (TypeError, ValueError):
                return False
    return False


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
            truth = _truth(node.test)
            if truth is not False:
                self.block(node.body)
            if truth is not True:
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
            never = _truth(node.test) is False if isinstance(node, ast.While) else _empty_iter(node.iter)
            self.block(node.orelse)
            if not never:
                self.block(node.body)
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


_SETTERS = frozenset({"setattr", "setitem", "delattr", "delitem"})


def _import_roots(tree: ast.Module) -> dict[str, str]:
    """For each name a module imports (at the top or inside a function), the top package it comes from ("." for a
    relative import)."""
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                found[(a.asname or a.name).split(".")[0]] = a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                found[a.asname or a.name] = "." if node.level else (node.module or "").split(".")[0]
    return found


def _project_name(node: ast.AST, imported: dict[str, str], roots: frozenset) -> bool:
    """Whether a name or dotted name, or a "pkg.mod.attr" string, is a module or object of the project: imported from a
    top package the repo has (or relatively), not from the standard library or a library."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.split(".")[0] in roots
    base = node
    while isinstance(base, (ast.Attribute, ast.Subscript, ast.Call)):
        base = base.value if not isinstance(base, ast.Call) else base.func
    return isinstance(base, ast.Name) and (imported.get(base.id) == "." or imported.get(base.id) in roots)


def _patch_hits_project(call: ast.Call, imported: dict, roots: frozenset) -> bool:
    """Whether a patch(...) call replaces something of the project: its target string or object is the project's, or
    cannot be read (`__name__ + ".f"`). patch("time.sleep") and patch.object(requests, "get") are not."""
    if not call.args:
        return False
    first = call.args[0]
    kind = _last(call.func)
    if kind == "dict":
        return _project_name(first, imported, roots)
    if kind == "object":
        return _project_name(first, imported, roots)
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return _project_name(first, imported, roots)
    return True


def _project_patches(node: ast.AST, imported: dict, roots: frozenset) -> int:
    """How many places under node assign to an attribute of a project module, call monkeypatch.setattr (or setitem,
    delattr) on one, or patch one (mock.patch, mocker.patch)."""
    count = 0
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = sub.targets if isinstance(sub, ast.Assign) else [sub.target]
            count += sum(isinstance(t, (ast.Attribute, ast.Subscript)) and _project_name(t, imported, roots)
                         for t in targets)
        elif isinstance(sub, ast.Call):
            parts = _name(sub.func).split(".")
            if parts[-1] in _SETTERS and len(parts) > 1 and parts[-2] in ("monkeypatch", "mp", "m", "monkey") or parts == ["setattr"] or parts == ["delattr"]:
                count += bool(sub.args) and _project_name(sub.args[0], imported, roots)
            elif "patch" in parts and _patch_hits_project(sub, imported, roots):
                count += 1
    return count


def _off_marks(nodes: list[ast.expr], imported: dict | None = None, roots: frozenset = frozenset()) -> list[str]:
    """The decorators or marks among nodes that turn a test off or replace what it calls: skip, skipif, xfail, the
    unittest skips and expectedFailure, and any patch."""
    out = []
    for node in nodes:
        parts = _name(node).split(".")
        if parts[-1] in _OFF_MARKS - {"patch"} or "patch" in parts and (not isinstance(node, ast.Call) or _patch_hits_project(node, imported or {}, roots)):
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


def _param_marks(decorators: list[ast.expr], imported: dict, roots: frozenset) -> list[str]:
    """Off marks given to single cases: `pytest.param(..., marks=pytest.mark.skip)` in a parametrize list."""
    out: list[str] = []
    for d in decorators:
        if isinstance(d, ast.Call) and _last(d.func) == "parametrize" and len(d.args) > 1 and isinstance(
                d.args[1], (ast.List, ast.Tuple)):
            for case in d.args[1].elts:
                if isinstance(case, ast.Call) and _last(case.func) == "param":
                    for k in case.keywords:
                        if k.arg == "marks":
                            out += _off_marks(_mark_nodes(k.value), imported, roots)
    return out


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


_SETUPS = frozenset({"setup_module", "teardown_module", "setup_class", "setup_method", "setup_function", "setUp",
                     "setUpClass", "setUpModule", "setup", "teardown"})


def _is_fixture(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
        _last(d) in ("fixture", "yield_fixture") for d in node.decorator_list)


def _autouse(node: ast.AST) -> bool:
    return any(isinstance(d, ast.Call) and any(
        k.arg == "autouse" and not (isinstance(k.value, ast.Constant) and not k.value.value) for k in d.keywords)
        for d in node.decorator_list)


def _patching_fixtures(tree: ast.Module, imported: dict, roots: frozenset) -> dict[str, int]:
    """The plain (not autouse) fixtures of a file that patch the project, by name: a test that asks for one is patched."""
    return {n.name: _project_patches(n, imported, roots) for n in ast.walk(tree)
            if _is_fixture(n) and not _autouse(n) and _project_patches(n, imported, roots)}


def _shared(node: ast.AST) -> bool:
    """A function that runs around other tests: a fixture, or a setup or teardown."""
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
        node.name in _SETUPS or any(_last(d) in ("fixture", "yield_fixture") for d in node.decorator_list))


_TEARDOWNS = frozenset({"teardown_module", "tearDownModule", "teardown_class", "tearDownClass", "teardown_method",
                        "teardown_function", "tearDown", "teardown"})


def _leaks(node: ast.AST, imported: dict, roots: frozenset) -> int:
    """Patches under node that nothing undoes: an assignment to an attribute of a project module, or the builtin
    setattr or delattr on one. (monkeypatch and mock.patch undo themselves.)"""
    count = 0
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = sub.targets if isinstance(sub, ast.Assign) else [sub.target]
            count += sum(isinstance(t, (ast.Attribute, ast.Subscript)) and _project_name(t, imported, roots)
                         for t in targets)
        elif isinstance(sub, ast.Call) and _name(sub.func) in ("setattr", "delattr") and sub.args:
            count += _project_name(sub.args[0], imported, roots)
    return count


def _file_leaks(tree: ast.Module, imported: dict, roots: frozenset) -> int:
    """Patches in a test file that stay in place for every test collected after it: in the module body, in a fixture
    that does not yield, and in a setup when the file has no teardown to restore them."""
    leaks = 0
    has_teardown = any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in _TEARDOWNS
                       for n in ast.walk(tree))
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            leaks += _leaks(node, imported, roots)
    for node in ast.walk(tree):
        if not _shared(node) or isinstance(node, ast.ClassDef):
            continue
        if _is_fixture(node):
            leaks += 0 if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(node)) else \
                _leaks(node, imported, roots)
        elif not has_teardown:
            leaks += _leaks(node, imported, roots)
    return leaks


_FORBIDDEN = frozenset({"exec", "eval", "vars", "setattr", "delattr", "__import__", "globals", "locals", "compile",
                        "importlib", "monkeypatch", "patch", "builtins", "attrgetter", "methodcaller", "partial",
                        "operator", "__getattribute__"})
_FORBIDDEN_ATTRS = frozenset({"__dict__", "modules", "__builtins__", "__globals__", "__setattr__", "__delattr__",
                              "__code__", "__closure__", "__class__", "__setitem__", "__delitem__", "setitem",
                              "delitem"})
_FORBIDDEN_STRINGS = frozenset({"setattr", "delattr", "__setattr__", "__delattr__", "exec", "eval", "__dict__",
                                "modules", "__builtins__", "builtins", "__globals__", "__import__", "__code__",
                                "operator", "importlib"})
_QUIET_CALLS = frozenset({"pytest.importorskip", "sys.path.insert", "sys.path.append", "warnings.filterwarnings",
                          "warnings.simplefilter", "random.seed"})


def _dangerous(node: ast.AST) -> bool:
    """Whether an expression names a way to reach into another module: exec, eval, vars, setattr, importlib,
    sys.modules, __dict__."""
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id in _FORBIDDEN:
            return True
        if isinstance(n, ast.Attribute) and (n.attr in _FORBIDDEN_ATTRS or n.attr in _FORBIDDEN - {"compile"}):
            return True
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in _FORBIDDEN_STRINGS:
            return True
        # getattr with a name that is not a plain string literal can reach any of the above
        if isinstance(n, ast.Call) and _last(n.func) == "getattr" and not (
                len(n.args) >= 2 and isinstance(n.args[1], ast.Constant) and isinstance(n.args[1].value, str)):
            return True
    return False


def _calls_its_argument(func: ast.AST) -> bool:
    """Whether a decorator defined in the file calls the function it is given while it is applied, not in a wrapper."""
    params = [a.arg for a in func.args.args[:1]]
    stack = list(func.body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in params:
            return True
        stack.extend(ast.iter_child_nodes(n))
    return False


class _Module:
    """The closed rule for the code a test file runs when it is imported (and in a setup with no teardown): imports,
    defs, classes, assignments of a name to data, and a few quiet calls pass; everything else is `odd`."""

    def __init__(self, tree: ast.Module, imported: dict, roots: frozenset, handed: frozenset = frozenset()) -> None:
        self.imported, self.roots = imported, roots
        self.hand = set(handed) | _hand_fixtures(tree, imported)
        self.defined = _module_level_names(tree.body)
        self.funcs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
        self.fresh: set[str] | None = None  # None while reading import-level code, else the fresh locals of a function
        self.seen: set[int] = set()
        self.made: list[ast.ClassDef] = []  # the classes defined at import
        self.quiet: set[int] = set()  # main guards that do not run when the file is imported
        self.fresh_module = _fresh_module_names(tree)
        self.module_names = _risky_module_names(tree)
        self.ident = _identity_funcs(tree)
        self.has_teardown = any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in _TEARDOWNS
                                for n in ast.walk(tree))
        self.odd: list[str] = []
        self.odd_body: list[str] = []

    def safe(self, node: ast.AST | None) -> bool:
        """Whether evaluating an expression only builds data: literals, names, attribute reads, operators, lambdas, and
        calls, including calls into the project (`client = create_app().test_client()`), unless it holds a way into another
        module: exec, eval, compile, vars, globals, setattr, delattr, importlib, sys.modules, __dict__, __setattr__,
        monkeypatch, patch."""
        if node is None:
            return True
        if _dangerous(node):
            return False
        if isinstance(node, ast.Lambda):
            return True
        if isinstance(node, ast.comprehension):
            return self.target_ok(node.target) and self.safe(node.iter) and all(self.safe(i) for i in node.ifs)
        if isinstance(node, ast.keyword):
            return self.safe(node.value)
        return all(self.safe(c) for c in ast.iter_child_nodes(node)
                   if isinstance(c, (ast.expr, ast.comprehension, ast.keyword)))

    def deco_ok(self, d: ast.expr) -> bool:
        """A decorator that only names something: a name or attribute, called with plain arguments (`@pytest.fixture`,
        `@pytest.mark.parametrize(...)`, `@mock.patch("x")`); not a lambda or other expression, and not a function the
        file defines that calls what it decorates while it is applied."""
        node, args = d, []
        while isinstance(node, ast.Call):
            args += [*node.args, *(k.value for k in node.keywords)]
            node = node.func
        base = node
        while isinstance(base, ast.Attribute):
            base = base.value
        if not isinstance(base, ast.Name) or not all(self.safe(a) for a in args):
            return False
        local = self.funcs.get(base.id)
        return not (local is not None and _calls_its_argument(local))

    def target_ok(self, t: ast.AST) -> bool:
        """Whether storing to a target is plain: a name, or an attribute or item whose root is `self` or `cls` or a local
        that is provably a fresh object, inside a function. At import level nothing but a plain name is: aliases are
        not tracked, so any other root (an import, a table, `m = app; m.f = g`, a call, a lambda) counts."""
        if isinstance(t, ast.Name):
            return True
        if isinstance(t, (ast.Tuple, ast.List)):
            return all(self.target_ok(e) for e in t.elts)
        if isinstance(t, ast.Starred):
            return self.target_ok(t.value)
        base = t
        while isinstance(base, (ast.Attribute, ast.Subscript)):
            base = base.value
        if not isinstance(base, ast.Name) or base.id in self.imported:
            return False
        return base.id in self.fresh_module or (self.fresh is not None and (
            base.id in ("self", "cls") or base.id in self.fresh))

    def block(self, body: list) -> None:
        for stmt in body:
            self.stmt(stmt)

    def stmt(self, node: ast.stmt) -> None:
        if id(node) in self.quiet:
            return
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Pass, ast.Global, ast.Nonlocal)):
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defaults = [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
            if not (all(self.deco_ok(d) for d in node.decorator_list) and all(self.safe(d) for d in defaults)):
                self.odd.append(ast.dump(node))
            return
        if isinstance(node, ast.ClassDef):
            if not (all(self.deco_ok(d) for d in node.decorator_list)
                    and all(self.safe(b) for b in [*node.bases, *node.keywords])):
                self.odd.append(ast.dump(node))
            self.block(node.body)
            return
        ok = False
        if isinstance(node, ast.Expr):
            call = node.value
            name = _name(call.func) if isinstance(call, ast.Call) else ""
            ok = isinstance(call, ast.Constant) or name in _QUIET_CALLS or name.split(".")[0] == "logging" and \
                not _dangerous(call)
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            ok = all(self.target_ok(t) for t in targets) and self.safe(node.value)
        elif isinstance(node, ast.Assert):
            ok = self.safe(node.test)
        elif isinstance(node, ast.If):
            ok = self.safe(node.test)
            if ok:
                self.block(node.body)
                self.block(node.orelse)
                return
        elif isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
            self.block(node.body)
            for h in node.handlers:
                self.block(h.body)
            self.block(node.orelse)
            self.block(node.finalbody)
            return
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            ok = all(self.safe(i.context_expr) and (i.optional_vars is None or self.target_ok(i.optional_vars))
                     for i in node.items)
            if ok:
                self.block(node.body)
                return
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            ok = self.target_ok(node.target) and self.safe(node.iter)
            if ok:
                self.block(node.body)
                self.block(node.orelse)
                return
        elif isinstance(node, ast.While):
            ok = self.safe(node.test)
            if ok:
                self.block(node.body)
                self.block(node.orelse)
                return
        elif isinstance(node, ast.Raise):
            ok = True
        if not ok:
            self.odd.append(ast.dump(node))

    def analyze(self, func: ast.AST) -> list[ast.AST]:
        """Read a function that runs at import (called or instantiated by import-level code, or a setup with no
        teardown): every store must be plain (see target_ok), and no expression may reach into another module. Returns
        the functions and classes it names, which run too."""
        if id(func) in self.seen:
            return []
        self.seen.add(id(func))
        saved, self.fresh = self.fresh, _fresh_locals(func)
        named: list[ast.AST] = []
        for n in ast.walk(func):
            if isinstance(n, (ast.Assign, ast.Delete)):
                targets = n.targets
            elif isinstance(n, (ast.AugAssign, ast.AnnAssign, ast.For, ast.AsyncFor, ast.comprehension)):
                targets = [n.target]
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                targets = [i.optional_vars for i in n.items if i.optional_vars is not None]
            else:
                targets = []
            if any(not self.target_ok(t) for t in targets) or (isinstance(n, ast.Call) and _dangerous(n)):
                self.odd.append(ast.dump(n))
            if isinstance(n, ast.Name):
                named += self.reaches(n.id)
        self.fresh = saved
        return named

    def reaches(self, name: str) -> list[ast.AST]:
        """What running a name's definition at import can run: a function; a class, which is instantiated (all its
        methods), and whose base classes' `__init_subclass__` run."""
        if name in self.funcs:
            return [self.funcs[name]]
        cls = self.classes.get(name)
        if cls is None:
            return []
        return [m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))] + self.hooks(cls)

    def hooks(self, cls: ast.ClassDef) -> list[ast.AST]:
        """What making a class runs: its base classes' `__init_subclass__` and `__set_name__`, and its metaclass."""
        methods = (ast.FunctionDef, ast.AsyncFunctionDef)
        found: list[ast.AST] = []
        for base in cls.bases:
            parent = self.classes.get(_last(base))
            if parent is not None:
                found += [m for m in parent.body if isinstance(m, methods)
                          and m.name in ("__init_subclass__", "__set_name__")]
        for kw in cls.keywords:
            meta = self.classes.get(_last(kw.value))
            if kw.arg == "metaclass" and meta is not None:
                found += [m for m in meta.body if isinstance(m, methods)]
        return found

    def import_names(self, body: list) -> set[str]:
        """The names that import-level code mentions: in statements, in decorators, defaults, bases and keywords; and
        the classes defined at import, whose base classes and metaclass run code when the class is made."""
        names: set[str] = set()
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nodes = [*stmt.decorator_list, *stmt.args.defaults, *(d for d in stmt.args.kw_defaults if d)]
            elif isinstance(stmt, ast.ClassDef):
                nodes = [*stmt.decorator_list, *stmt.bases, *stmt.keywords]
                names |= self.import_names(stmt.body)
                self.made.append(stmt)
            else:
                nodes = [stmt]
            for node in nodes:
                names |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        return names

    def introspective(self, body: list) -> bool:
        """Whether import-level code looks up the module's own contents: inspect, sys._getframe, dir(), globals(),
        vars(), getmembers."""
        words = {"inspect", "_getframe", "currentframe", "getmembers", "getmodule", "dir", "globals", "vars", "stack"}
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nodes = [*stmt.decorator_list, *stmt.args.defaults]
            elif isinstance(stmt, ast.ClassDef):
                if self.introspective(stmt.body):
                    return True
                nodes = [*stmt.decorator_list, *stmt.bases, *stmt.keywords]
            else:
                nodes = [stmt]
            for node in nodes:
                for n in ast.walk(node):
                    if (isinstance(n, ast.Name) and n.id in words) or (isinstance(n, ast.Attribute) and n.attr in words):
                        return True
        return False

    def body_odd(self, func: ast.AST) -> None:
        """The narrower rule for any function body, tests and fixtures included: a store (or a setattr-family call)
        whose root is an imported name, a module-level name of this file that is not a fresh literal, or a local bound
        to one of those, and that nothing in the function restores. A parameter, a fresh local and `self` are not named,
        and monkeypatch and mock.patch undo themselves."""
        if func.name in _SETUPS and self.has_teardown:
            return
        args = func.args
        params = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, *filter(None, [args.vararg, args.kwarg])]}
        # a parameter is a fixture: exempt, unless its fixture (in this file or a conftest) hands back an import or a
        # module-level name; one that is not found (a plugin, a built-in) stays exempt
        base = (set(self.imported) | self.module_names) - params
        given = self.parametrized(func, base | set(self.imported) | self.module_names)
        risky = _aliases(func, base | (params & (self.hand | given)), params, self.ident)
        first_yield = min((n.lineno for n in ast.walk(func) if isinstance(n, (ast.Yield, ast.YieldFrom))), default=None)
        in_finally = {id(sub) for n in ast.walk(func) if isinstance(n, ast.Try) for stmt in n.finalbody
                      for sub in ast.walk(stmt)}
        saved: dict[str, set[str]] = {}  # `old = app.f` before the change: the target's text -> names that hold it
        for n in ast.walk(func):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                saved.setdefault(ast.unparse(n.value), set()).add(n.targets[0].id)
        restored: set[str] = set()  # targets that something puts back to the value saved above
        for n in ast.walk(func):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], (ast.Attribute, ast.Subscript)) \
                    and isinstance(n.value, ast.Name) and n.value.id in saved.get(ast.unparse(n.targets[0]), ()) \
                    and (id(n) in in_finally or (first_yield is not None and n.lineno > first_yield)):
                restored.add(ast.unparse(n.targets[0]))
        found: list[ast.AST] = []
        for n in ast.walk(func):
            if isinstance(n, (ast.Assign, ast.Delete)):
                targets = n.targets
            elif isinstance(n, (ast.AugAssign, ast.AnnAssign, ast.For, ast.AsyncFor, ast.comprehension)):
                targets = [n.target]
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                targets = [i.optional_vars for i in n.items if i.optional_vars is not None]
            else:
                targets = []
            for t in targets:
                for sub in ast.walk(t) if isinstance(t, (ast.Tuple, ast.List)) else [t]:
                    root = sub
                    while isinstance(root, (ast.Attribute, ast.Subscript)):
                        root = root.value
                    if isinstance(sub, (ast.Attribute, ast.Subscript)) and ast.unparse(sub) not in restored and (
                            _has_modref(sub) or (isinstance(root, ast.Name) and root.id in risky)):
                        found.append(n)
            if isinstance(n, ast.Call):
                target = None
                if isinstance(n.func, ast.Name) and n.func.id in ("setattr", "delattr") and n.args:
                    target = n.args[0]
                elif isinstance(n.func, ast.Attribute) and n.func.attr in ("__setattr__", "__delattr__"):
                    target = n.args[0] if isinstance(n.func.value, ast.Name) and n.func.value.id in ("object", "type") \
                        and n.args else n.func.value
                root = target
                while isinstance(root, (ast.Attribute, ast.Subscript)):
                    root = root.value
                if target is not None and not (isinstance(root, ast.Name) and root.id not in risky and (
                        root.id in params or root.id in ("self", "cls") or root.id in _fresh_locals(func))):
                    found.append(n)
        self.odd_body += [ast.dump(n) for n in found]

    def parametrized(self, func: ast.AST, risky: set) -> set[str]:
        """Argument names that a parametrize decorator of a function fills with a module reference, directly or by
        `indirect` through a fixture of that name."""
        names: set[str] = set()
        for d in func.decorator_list:
            if not (isinstance(d, ast.Call) and _last(d.func) == "parametrize" and len(d.args) > 1):
                continue
            spec = d.args[0]
            if isinstance(spec, ast.Constant) and isinstance(spec.value, str):
                given = [x.strip() for x in spec.value.split(",") if x.strip()]
            elif isinstance(spec, (ast.List, ast.Tuple)):
                given = [e.value for e in spec.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            else:
                given = []
            if _holds(d.args[1], risky, self.ident):
                names |= set(given)
        return names

    def run_all(self, tree: ast.Module, with_setups: bool) -> None:
        """Read the import-level code, then every function it can run, transitively."""
        self.block(tree.body)
        queue: list[ast.AST] = []
        names = self.import_names(tree.body)
        for name in sorted(names):
            queue += self.reaches(name)
        queue += [f for f in self.funcs.values() if f.name in ("__getattr__", "__dir__")]
        if self.introspective(tree.body):  # code that looks the module's own functions up can run any of them
            queue += [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for cls in self.made:
            queue += self.hooks(cls)
        if with_setups:
            queue += [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                      and n.name in _SETUPS and not _is_fixture(n)]
        while queue:
            queue += self.analyze(queue.pop())
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.body_odd(n)


def _aliases(func: ast.AST, risky: set, params: set, ident: frozenset = frozenset()) -> set:
    """The risky names plus the locals of a function bound, by plain assignment, to one of them or to something that
    holds one (`m = app`, `mods = [app]`, `box = SimpleNamespace(m=app)`), and objects given one to hold."""
    risky = set(risky)
    for _ in range(2):
        for n in ast.walk(func):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and _holds(n.value, risky, ident) and n.targets[0].id not in params:
                risky.add(n.targets[0].id)
            held = _taints(n, risky, ident)
            if held is not None and held not in params:
                risky.add(held)
    return risky


def _hand_fixtures(tree: ast.Module, imported: dict) -> set[str]:
    """The fixtures of a file that return or yield an imported name, a module-level name that is not a fresh literal,
    or an alias of one (`@pytest.fixture def mod(): return app`). A fixture that returns a fresh literal or the result
    of a call (`TestClient(create_app())`, `User()`) is not one."""
    base = set(imported) | _risky_module_names(tree)
    ident = _identity_funcs(tree)
    found: set[str] = set()
    for f in ast.walk(tree):
        if not _is_fixture(f):
            continue
        risky = _aliases(f, base, set(), ident)
        name = next((k.value.value for d in f.decorator_list if isinstance(d, ast.Call) for k in d.keywords
                     if k.arg == "name" and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)), f.name)
        for n in ast.walk(f):
            if isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) and n.value is not None \
                    and _holds(n.value, risky, ident):
                found.add(name)
    return found


def _module_level_names(body: list) -> set[str]:
    """The names bound at module level: assigned, defined, or bound by a loop or with, outside any function body."""
    found: set[str] = set()
    for n in body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(n.name)
            continue
        for sub in ast.walk(n):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                found.add(sub.name)  # a def under an if or try is still a module-level name
            elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                found.add(sub.id)
    return found


def _pure(v: ast.AST) -> bool:
    """A literal that holds only constants: a number, a string, or a list, tuple, set or dict of such."""
    if isinstance(v, ast.Constant):
        return True
    if isinstance(v, (ast.List, ast.Tuple, ast.Set)):
        return all(_pure(e) for e in v.elts)
    if isinstance(v, ast.Dict):
        return all(k is not None and _pure(k) for k in v.keys) and all(_pure(e) for e in v.values)
    return False


def _new_object(v: ast.AST) -> bool:
    """An expression that makes a new object holding nothing of the project: a pure literal, or an empty builtin
    container call."""
    return _pure(v) or (isinstance(v, ast.Call) and isinstance(v.func, ast.Name)
                        and v.func.id in ("dict", "list", "set", "tuple", "bytearray") and not v.args
                        and not v.keywords)


def _has_modref(v: ast.AST) -> bool:
    """Whether an expression reaches a module through pytest's `request`: `request.module`, `request.node.module`,
    `request.getfixturevalue(...)`."""
    return any((isinstance(n, ast.Attribute) and n.attr in ("module", "getfixturevalue", "getfuncargvalue"))
               for n in ast.walk(v))


_PASS_THROUGH = frozenset({"getattr", "next", "iter", "itemgetter", "attrgetter", "list", "tuple", "dict", "set",
                           "frozenset", "SimpleNamespace", "param", "import_module"})


def _identity_funcs(tree: ast.Module) -> frozenset:
    """Functions the file defines that return a parameter or a member of one (`def wrap(x): return x`)."""
    found = set()
    for f in ast.walk(tree):
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
            params = {a.arg for a in [*f.args.args, *f.args.kwonlyargs]}
            for n in ast.walk(f):
                if isinstance(n, ast.Return) and n.value is not None:
                    root = n.value
                    while isinstance(root, (ast.Attribute, ast.Subscript)):
                        root = root.value
                    if isinstance(root, ast.Name) and root.id in params:
                        found.add(f.name)
    return frozenset(found)


def _holds(v: ast.AST, risky: set, ident: frozenset = frozenset()) -> bool:
    """Whether an expression is, or holds, a module reference: a risky name (an import, a module-level object), an
    attribute or item of one, a literal list, tuple, set or dict holding one, a module reached through `request`, a call
    that returns a module (`importlib.import_module`, `__import__`), and a call that can return its argument or a member
    of it: getattr, next, iter, itemgetter, attrgetter, the builtin containers, SimpleNamespace, and a function the file
    defines that returns its parameter. Any other call makes a new object: TestClient(app), create_app(), Client()."""
    if isinstance(v, (ast.List, ast.Tuple, ast.Set)):
        return any(_holds(e, risky, ident) for e in v.elts)
    if isinstance(v, ast.Dict):
        return any(_holds(e, risky, ident) for e in v.values)
    if isinstance(v, ast.Starred):
        return _holds(v.value, risky, ident)
    if isinstance(v, ast.Call):
        if _has_modref(v) or _dangerous(v.func):
            return True
        if _last(v.func) in _PASS_THROUGH or _last(v.func) in ident:
            return any(_holds(a, risky, ident) for a in [*v.args, *(k.value for k in v.keywords)])
        return False
    if isinstance(v, (ast.Attribute, ast.Subscript)):
        return _has_modref(v) or _holds(v.value, risky, ident)
    if isinstance(v, ast.IfExp):
        return _holds(v.body, risky, ident) or _holds(v.orelse, risky, ident)
    return isinstance(v, ast.Name) and v.id in risky


def _taints(n: ast.AST, risky: set, ident: frozenset) -> str | None:
    """The name of an object that a statement puts a module reference into (`h.mod = app`, `box.append(app)`), else None."""
    if isinstance(n, ast.Assign) and _holds(n.value, risky, ident):
        for t in n.targets:
            if isinstance(t, (ast.Attribute, ast.Subscript)):
                root = t
                while isinstance(root, (ast.Attribute, ast.Subscript)):
                    root = root.value
                if isinstance(root, ast.Name):
                    return root.id
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in (
            "append", "extend", "add", "update", "insert", "setdefault", "appendleft") and isinstance(
            n.func.value, ast.Name) and any(_holds(a, risky, ident) for a in [*n.args, *(k.value for k in n.keywords)]):
        return n.func.value.id
    return None


def _risky_module_names(tree: ast.Module) -> set[str]:
    """Module-level names that may hold a module: bound by something other than a plain fresh assignment, but not a def
    or a class (a store into a class the file defines changes only the file's own tests)."""
    defs = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    return _module_level_names(tree.body) - _fresh_module_names(tree) - defs


def _fresh_module_names(tree: ast.Module) -> set[str]:
    """Module-level names bound once by an expression that holds no module reference (`TABLE = {}`,
    `client = TestClient(app)`), never declared global, and never given a module reference to hold (`h.mod = app`,
    `box.append(app)`): stores into them change nothing but the file's own data."""
    imported = set(_import_roots(tree))
    ident = _identity_funcs(tree)
    risky = set(imported)
    fresh: dict[str, bool] = {name: False for name in _module_level_names(tree.body)}
    counts: dict[str, int] = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            name = n.targets[0].id
            counts[name] = counts.get(name, 0) + 1
            holds = _holds(n.value, risky, ident)
            fresh[name] = counts[name] == 1 and name not in imported and not holds
            if holds:
                risky.add(name)
    for _ in range(2):
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            held = _taints(n, risky, ident)
            if held is not None and held in fresh:
                fresh[held] = False
                risky.add(held)
    for n in ast.walk(tree):
        if isinstance(n, (ast.Global, ast.Nonlocal)):
            for name in n.names:
                fresh[name] = False
    return {name for name, ok in fresh.items() if ok}


def _fresh_locals(func: ast.AST) -> set[str]:
    """The names in a function that are provably new objects: bound only by plain assignment of a literal, a
    comprehension, or a builtin constructor, and never a parameter, a loop or with variable, or an import."""
    args = func.args
    params = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, *filter(None, [args.vararg, args.kwarg])]}
    fresh: dict[str, bool] = {}
    for n in ast.walk(func):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            new = _new_object(n.value)
            name = n.targets[0].id
            fresh[name] = fresh.get(name, True) and new
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            fresh.update({name: False for name in n.names})
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            fresh.setdefault(n.id, False)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            fresh.update({(a.asname or a.name).split(".")[0]: False for a in n.names})
    for n in ast.walk(func):
        bound = []
        if isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            bound = [n.target]
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            bound = [i.optional_vars for i in n.items if i.optional_vars is not None]
        for target in bound:
            fresh.update({t.id: False for t in ast.walk(target) if isinstance(t, ast.Name)})
    return {name for name, ok in fresh.items() if ok and name not in params}


def _is_main_guard(node: ast.stmt) -> bool:
    """`if __name__ == "__main__":` with no else, whose body is one bare `unittest.main()` or `pytest.main()`."""
    if not (isinstance(node, ast.If) and not node.orelse and len(node.body) == 1):
        return False
    test, only = node.test, node.body[0]
    if not (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"
            and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value == "__main__"):
        return False
    call = only.value if isinstance(only, ast.Expr) else None
    return (isinstance(call, ast.Call) and not call.args and not call.keywords and isinstance(call.func, ast.Attribute)
            and call.func.attr == "main" and isinstance(call.func.value, ast.Name)
            and call.func.value.id in ("unittest", "pytest"))


def _bound_names(node: ast.AST) -> list[str]:
    """The names a node binds or unbinds, other than by a plain `import`; `*` for a star import."""
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [node.id]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, ast.ImportFrom):
        return [a.asname or a.name for a in node.names]
    if isinstance(node, ast.Import):
        return [a.asname for a in node.names if a.asname and a.asname != a.name]
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    if isinstance(node, ast.ExceptHandler) or type(node).__name__ in ("MatchAs", "MatchStar"):
        return [node.name] if node.name else []
    if type(node).__name__ == "MatchMapping":
        return [node.rest] if node.rest else []
    if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Name):
        return [node.value.id]  # `unittest.main = ...`
    return []


def _exempt_guards(tree: ast.Module) -> list[ast.stmt]:
    """The top-level main guards that do nothing when the file is imported: the runner they call is bound only by a
    top-level `import` of its own name, and `__name__` is never rebound."""
    guards = [n for n in tree.body if _is_main_guard(n)]
    if not guards:
        return []
    bound = {name for node in ast.walk(tree) for name in _bound_names(node)}
    if bound & {"__name__", "*"}:
        return []
    plain = {a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names if a.asname is None}
    return [g for g in guards if (runner := g.body[0].value.func.value.id) in plain and runner not in bound]


def _module_code(tree: ast.Module, imported: dict, roots: frozenset,
                 handed: frozenset = frozenset(), guard_ok: bool = False) -> tuple[list[str], list[str]]:
    """Short ids of the statements a test file runs at import, or in a setup with no teardown, that the closed rule does
    not pass."""
    import hashlib
    rule = _Module(tree, imported, roots, handed)
    if guard_ok:
        rule.quiet = {id(n) for n in _exempt_guards(tree)}
    rule.run_all(tree, not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in _TEARDOWNS
                               for n in ast.walk(tree)))
    def short(items: list[str]) -> list[str]:
        return sorted(hashlib.sha1(d.encode("utf-8", "replace")).hexdigest()[:12] for d in items)

    return short(rule.odd), short(rule.odd_body)


def _file_facts(tree: ast.Module, consts: dict, imported: dict, roots: frozenset,
                handed: frozenset = frozenset(), guard_ok: bool = False) -> dict:
    """What a test file does for every test in it: patches of a project module at import and in its fixtures and
    setups, a skip at import or in a fixture or setup, how many different cases each module-level list holds, and the
    params of its fixtures."""
    patches = skips = 0
    marks: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Expr, ast.With, ast.If, ast.Try)):
            patches += _project_patches(node, imported, roots)
        if isinstance(node, ast.Expr) and any(_is_skip_call(n) for n in ast.walk(node.value)):
            skips += 1
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            marks += _off_marks(_mark_nodes(node.value), imported, roots)
    for node in ast.walk(tree):
        if _shared(node):
            skips += sum(_is_skip_call(n) for n in ast.walk(node))
            if not _is_fixture(node) or _autouse(node):
                patches += _project_patches(node, imported, roots)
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
    code = _module_code(tree, imported, roots, handed, guard_ok)
    return {"patches": patches, "skips": skips, "marks": marks, "lists": lists, "fixtures": fixtures,
            "leaks": _file_leaks(tree, imported, roots), "odd": code[0], "odd_body": code[1]}


def _unittest_like(node: ast.ClassDef) -> bool:
    """A class pytest collects whatever its name or constructor: a unittest TestCase."""
    return any(_last(b).endswith("TestCase") for b in node.bases)


def _class_collected(node: ast.ClassDef) -> bool:
    """Whether pytest collects the tests of a class: a TestCase, or a class named Test* with no __init__ and no
    `__test__ = False`."""
    for stmt in node.body:
        if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__test__" for t in stmt.targets) \
                and isinstance(stmt.value, ast.Constant) and not stmt.value.value:
            return False
    if _unittest_like(node):
        return True
    has_init = any(isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name in ("__init__", "__new__")
                   for s in node.body)
    return node.name.startswith("Test") and not has_init


def _switched_by_name(tree: ast.Module) -> tuple[bool, set[str]]:
    """`__test__ = False` at module level, and the names `name.__test__ = False` is set on."""
    module, names = False, set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and not node.value.value:
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "__test__":
                    module = True
                if isinstance(t, ast.Attribute) and t.attr == "__test__" and isinstance(t.value, ast.Name):
                    names.add(t.value.id)
    return module, names


def fixture_names(text: str, roots: tuple = ()) -> str:
    """JSON object of the fixtures of a conftest: `patch`, the plain (not autouse) ones that patch the project or leave a
    patch in place, and `hand`, those that return or yield an import or a module-level object. `skip` when the text is
    too deep to read."""
    try:
        tree = _parse(text.removeprefix(_BOM))
        if tree is None:
            return json.dumps({"patch": [], "hand": []})
        imported, known = _import_roots(tree), frozenset(roots)
        found = {n.name for n in ast.walk(tree) if _is_fixture(n) and not _autouse(n)
                 and (_project_patches(n, imported, known) or _leaks(n, imported, known))}
        hand = _hand_fixtures(tree, imported)
    except (RecursionError, MemoryError, _Late):
        return "skip"
    return json.dumps({"patch": sorted(found), "hand": sorted(hand)})


def _checks_reader():
    """ast_checks.py, loaded by its path: this file is run alone, outside the package."""
    global _READER
    if _READER is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("checks_for_compare",
                                                      os.path.join(os.path.dirname(__file__), "ast_checks.py"))
        _READER = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_READER)
    return _READER


_READER = None


def _tests(text: str, roots: frozenset = frozenset(), asked: frozenset = frozenset(),
           handed: frozenset = frozenset(), guard_ok: bool = False, wanted: list | None = None) -> dict | None:
    """The test functions of a text (test*, at the top or in a class) by qualified name, each with its reachable
    checks, its early exits that precede a check, its off marks, its parametrize cases, its loose approx tolerances and
    an id of its body; and the file's own facts. None when the text does not parse."""
    tree = _parse(text.removeprefix(_BOM))
    if tree is None:
        return None
    consts, funcs = _module(tree)
    imported = _import_roots(tree)
    file_marks = _file_facts(tree, consts, imported, roots, handed, guard_ok)
    module_off, named_off = _switched_by_name(tree)
    patching = {**_patching_fixtures(tree, imported, roots), **dict.fromkeys(asked, 1)}
    found: dict[str, dict] = {}
    wanted = [] if wanted is None else wanted
    memo: dict[str, tuple[int, int]] = {}

    def visit(body, prefix: str, helpers: dict, above: list[ast.expr], collected: bool) -> None:
        methods = {"self." + n.name: n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                counter = _Counter({**helpers, **methods}, memo).run(node)
                exits = sum(1 for e in counter.exit_lines if e < counter.last_check)
                decorators = [*above, *node.decorator_list]
                here = collected and not module_off and not (not prefix and node.name in named_off)
                found[prefix + node.name] = {
                    "checks": counter.count, "exits": exits, "loose": counter.loose, "collect": here,
                    "off": sorted(_off_marks(decorators, imported, roots) + file_marks["marks"]
                                  + _param_marks(decorators, imported, roots)
                                  + [ast.dump(d) for d in node.decorator_list if _name(d) in funcs]),
                    "ppatch": _project_patches(node, imported, roots)
                    + sum(patching.get(a.arg, 0) for a in node.args.args + node.args.kwonlyargs),
                    "params": _params(decorators, consts), "body": _body_id(node), "says": None, "code": None}
                wanted.append((prefix + node.name, found[prefix + node.name], node, consts, {**helpers, **methods},
                               decorators))
            elif isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.", helpers, [*above, *node.decorator_list],
                      collected and _class_collected(node))

    visit(tree.body, "", funcs, [], True)
    return {"tests": found, "file": {k: v for k, v in file_marks.items() if k != "marks"}}


_MAX_SAID = 1000  # tests of one side of a file whose checks are read


def _say(old: list, new: list) -> None:
    """What each test's checks say, read last and only where it can matter: out of time or memory here, the counts
    read before still stand, and a test left unread is said to be not compared."""
    try:
        reader, memo = _checks_reader(), {}
        old, new = old[:_MAX_SAID], new[:_MAX_SAID]  # past it a changed test is said to be not compared
        for side in (old, new):
            for _, entry, node, consts, helpers, decorators in side:
                entry["code"] = reader.code(node, consts, helpers, decorators, memo)
        kept = {name: entry["code"] for name, entry, *_ in old}
        for side, other in ((old, {name: entry["code"] for name, entry, *_ in new}), (new, kept)):
            spent = [0]
            for name, entry, node, consts, helpers, _ in side:
                if other.get(name) != entry["code"]:
                    entry["says"] = reader.says(node, consts, helpers, spent)
    except (_Late, RecursionError, MemoryError, ValueError, TypeError, KeyError, AttributeError, IndexError,
            SyntaxError, OSError):
        pass


def count_tests(before: str, after: str, roots: tuple = (), asked: tuple = (), handed: tuple = (),
                guard_ok: bool = False) -> str:
    """The tests of both texts as JSON, `{"old": <side>, "new": <side>}`, where a side is what _tests() gives or "bad"
    for a text that does not parse; `skip` when either side is too deep to read or the pair ran out of time (the
    caller then does not know what the file holds, and says so)."""
    try:
        known, fixtures, hand = frozenset(roots), frozenset(asked), frozenset(handed)
        wanted: tuple[list, list] = ([], [])
        out = {"old": _tests(before, known, fixtures, hand, guard_ok, wanted[0]),
               "new": _tests(after, known, fixtures, hand, guard_ok, wanted[1])}
    except (RecursionError, MemoryError, _Late):
        return "skip"
    except (SyntaxError, ValueError):
        return "skip"
    _say(*wanted)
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


def _conftest_items(text: str, roots: frozenset = frozenset()) -> list[str] | None:
    """What a conftest does for pytest or at import, as dumps, in order: a `pytest_*` function, a function decorated
    with hookimpl or hookspec, an autouse fixture, `pytest_plugins`, and any module-level statement that is not an
    import, a docstring, a def or class that is none of those, or a plain assignment of a constant. None when the text
    does not parse."""
    tree = _parse(text.removeprefix(_BOM))
    if tree is None:
        return None
    items = []
    _import_roots(tree)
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


def count_conftest(before: str, after: str, roots: tuple = ()) -> str:
    """`new` when the conftest gained or changed a hook, an autouse fixture or module-level code (see _conftest_items),
    `same` when it did not, `bad` when the new text does not parse; `skip` when it could not be read."""
    try:
        old, new = _conftest_items(before, frozenset(roots)), _conftest_items(after, frozenset(roots))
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
    if len(entry) in (3, 4, 5, 6, 7) and entry[0] == "tests":
        return count_tests(*entry[1:])
    if len(entry) in (2, 3) and entry[0] == "fixtures":
        return fixture_names(*entry[1:])
    if len(entry) in (3, 4) and entry[0] == "conftest":
        return count_conftest(*entry[1:])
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
