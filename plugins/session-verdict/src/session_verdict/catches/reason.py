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


def _call_name(node) -> str:
    func = node.func if isinstance(node, ast.Call) else None
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def _checks(node) -> list:
    """The statements and calls that can fail the test."""
    found = []
    for n in ast.walk(node):
        name = _call_name(n)
        if isinstance(n, ast.Assert) or name.startswith(("assert", "expect", "check", "verify")) \
                or name in ("raises", "warns", "fail"):
            found.append(n)
    return found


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


def _stand_in(node) -> bool:
    replaced = any(isinstance(n, ast.Call) and _call_name(n) in ("patch", "object", "setattr", "MagicMock", "Mock",
                                                                  "create_autospec", "AsyncMock")
                   for n in ast.walk(node))
    return replaced and any(isinstance(n, ast.Call) and _call_name(n) in ("MagicMock", "Mock", "patch", "setattr",
                                                                          "AsyncMock") for n in ast.walk(node))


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


def reason(node) -> str:
    """The likeliest reason, strongest sign first."""
    checks = _checks(node)
    if not checks:
        return "no_check"
    if _swallows(node):
        return "swallowed"
    if _stand_in(node):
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
