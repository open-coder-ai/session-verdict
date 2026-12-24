"""Why a test may have noticed nothing, read from its own syntax tree: a key of data/catches.json "reasons"."""
from __future__ import annotations

import ast

from .find import tests_in


def test_node(tree: ast.Module, cls: str | None, name: str):
    """The function node of a test, or None."""
    return next((n for c, n, _ in tests_in(tree) if c == cls and n.name == name), None)


def names_in(tree: ast.Module, node) -> set[str]:
    """Every name and attribute the test uses, with the names its file imports for those."""
    found = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            found.add(n.id)
        elif isinstance(n, ast.Attribute):
            found.add(n.attr)
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            found.update(a.name for a in n.names if (a.asname or a.name) in found)
    return found


_FILE_CALLS = frozenset({"isfile", "isdir", "exists", "getsize", "stat", "listdir", "scandir", "walk", "glob", "rglob",
                         "iterdir", "read_text", "read_bytes", "open"})


def _module_stem(dotted: str) -> str:
    return dotted.rsplit(".", 1)[-1]


def imported_values(tree: ast.Module, node) -> set[tuple[str, str]]:
    """(module, name) for every value the test takes from an imported module: `from m import NAME` or `m.NAME`."""
    used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    found, aliases = set(), {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            module = _module_stem(n.module or "")
            for a in n.names:
                shown = a.asname or a.name
                aliases[shown] = a.name
                if shown in used and module:
                    found.add((module, a.name))
        elif isinstance(n, ast.Import):
            for a in n.names:
                aliases[a.asname or a.name.split(".")[0]] = _module_stem(a.name)
    for n in ast.walk(node):
        if isinstance(n, ast.Attribute):
            base = n.value
            if isinstance(base, ast.Name) and base.id in aliases:
                found.add((aliases[base.id], n.attr))
    return found


def looks_at_files(node) -> bool:
    """Whether the test itself asks about files or folders."""
    return any(isinstance(n, ast.Call) and _call_name(n) in _FILE_CALLS for n in ast.walk(node))


def calls_test_code(tree: ast.Module, node, test_modules: set) -> bool:
    """Whether the test calls a function kept with the tests: one of its own file, or of another test module."""
    local = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and _module_stem(n.module or "") in test_modules:
            local.update(a.asname or a.name for a in n.names)
    called = {n.func.id for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    return bool(called & local)


def _call_name(node) -> str:
    func = node.func if isinstance(node, ast.Call) else None
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def _is_check(n) -> bool:
    name = _call_name(n).lstrip("_")
    return isinstance(n, ast.Assert) or name.startswith(("assert", "expect", "verify")) \
        or name in ("raises", "warns", "fail")


def _checks(tree: ast.Module, node) -> list:
    """The statements and calls that can fail the test, a helper of its own file that asserts counted as one."""
    helpers = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
               and not n.name.startswith("test") and any(_is_check(c) for c in ast.walk(n))}
    return [n for n in ast.walk(node) if _is_check(n) or (_call_name(n) in helpers and n is not node)]


def _swallows(node) -> bool:
    for n in ast.walk(node):
        if isinstance(n, ast.Try):
            for handler in n.handlers:
                broad = handler.type is None or any(
                    isinstance(t, ast.Name) and t.id in ("Exception", "BaseException", "AssertionError")
                    for t in ast.walk(handler.type))
                if broad and not any(isinstance(s, ast.Raise) or _call_name(s) == "fail"
                                     for stmt in handler.body for s in ast.walk(stmt)):
                    return True
        elif isinstance(n, ast.Call) and _call_name(n) == "suppress":
            return True
    return False


_MOCKS = frozenset({"MagicMock", "Mock", "AsyncMock", "create_autospec", "NonCallableMock"})


def _replaced(node) -> set[str]:
    """The names the test patches: `patch("a.b.X")`, `patch.object(o, "X")`, `setattr(o, "X", ...)`."""
    found = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and _call_name(n) in ("patch", "object", "setattr"):
            for arg in n.args[:2]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.add(arg.value.rsplit(".", 1)[-1])
                    break
    return found


def _stand_in(node, checks: list) -> bool:
    """The test calls the very thing it replaced, or checks nothing but a mock it made and gave to no one.

    A patched limit or a patched neighbour the code reads is not a stand-in for the code.
    """
    called = {_call_name(n) for n in ast.walk(node) if isinstance(n, ast.Call)}
    if _replaced(node) & called:
        return True
    mocks = {t.id for n in ast.walk(node) if isinstance(n, ast.Assign) and _call_name(n.value) in _MOCKS
             for t in n.targets if isinstance(t, ast.Name)}
    handed = {a.id for n in ast.walk(node) if isinstance(n, ast.Call)
              for a in [*n.args, *(k.value for k in n.keywords)] if isinstance(a, ast.Name)}
    if not mocks or mocks & handed:
        return False

    def reads(check) -> set[str]:
        parts = [check.test] if isinstance(check, ast.Assert) else [check.func, *check.args]
        return {n.id for part in parts for n in ast.walk(part) if isinstance(n, ast.Name)} - {"self", "pytest"}

    return all(reads(c) and reads(c) <= mocks for c in checks)


def read_by_checks(tree: ast.Module, node) -> set[str]:
    """The functions and attributes whose results the checks read, followed back through the test's assignments."""
    def names(expr) -> set[str]:
        return {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)} \
            | {n.attr for n in ast.walk(expr) if isinstance(n, ast.Attribute)}

    found = set()
    for check in _checks(tree, node):
        found |= names(check)
    given: dict[str, set[str]] = {}
    for n in ast.walk(node):
        if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and n.value is not None:
            for target in n.targets if isinstance(n, ast.Assign) else [n.target]:
                for name in names(target):
                    given.setdefault(name, set()).update(names(n.value))
        elif isinstance(n, (ast.For, ast.comprehension)):
            for name in names(n.target):
                given.setdefault(name, set()).update(names(n.iter))
        elif isinstance(n, ast.withitem) and n.optional_vars is not None:
            for name in names(n.optional_vars):
                given.setdefault(name, set()).update(names(n.context_expr))
    todo = list(found)
    while todo:
        for more in given.get(todo.pop(), ()):
            if more not in found:
                found.add(more)
                todo.append(more)
    return found


def _own_values(node, checks: list) -> bool:
    """Every checked name was given a plain value by the test itself."""
    plain: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Assign):
            try:
                ast.literal_eval(n.value)
            except (ValueError, TypeError, SyntaxError, RecursionError):
                continue
            for target in n.targets:
                while isinstance(target, (ast.Attribute, ast.Subscript)):
                    target = target.value
                if isinstance(target, ast.Name):
                    plain.add(target.id)
    used = set()
    for check in checks:
        parts = [check.test] if isinstance(check, ast.Assert) else check.args
        used.update(n.id for part in parts for n in ast.walk(part) if isinstance(n, ast.Name))
    return bool(used) and used <= plain


def _cannot_fail(check) -> bool:
    test = check.test if isinstance(check, ast.Assert) else check.args[0] if check.args else None
    if test is None:
        return False
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        if any(isinstance(v, ast.Constant) and v.value for v in test.values):
            return True
        shown = [ast.dump(v) for v in test.values]
        return any(ast.dump(ast.Compare(v.left, [ast.IsNot()], v.comparators)) in shown for v in test.values
                   if isinstance(v, ast.Compare) and isinstance(v.ops[0], ast.Is))
    if isinstance(test, ast.Compare) and isinstance(test.ops[0], ast.Eq):
        return ast.dump(test.left) == ast.dump(test.comparators[0])
    return _call_name(test) == "isinstance" and len(test.args) == 2 and getattr(test.args[1], "id", "") == "object"


def reason(tree: ast.Module, node) -> str:
    """The likeliest reason, strongest sign first; "other" when the test shows no sign it could not fail."""
    checks = _checks(tree, node)
    if not checks:
        return "no_check"
    if _swallows(node):
        return "swallowed"
    if _stand_in(node, checks):
        return "stand_in"
    if all(_cannot_fail(c) for c in checks):
        return "cannot_fail"
    if _own_values(node, checks):
        return "own_value"
    top = {id(n) for stmt in node.body for n in ([stmt, stmt.value] if isinstance(stmt, ast.Expr) else [stmt])}
    if not any(id(c) in top for c in checks) and any(isinstance(s, (ast.For, ast.While, ast.If, ast.FunctionDef))
                                                     for s in node.body):
        return "guarded"
    return "other"
