"""What each check of a test says, and whether a kept test now checks less strictly (weaken.py; Python only).

says() turns a test function into records: what is checked, how (exact, within a tolerance, a bound, contained, a type,
only truthy), against what, and whether it runs only under a condition, inside a non-raising `except`, or inside
`raises(AssertionError)`. Module constants, single-assigned locals and same-file helpers are written out. compare()
pairs the base's records with the working tree's. It runs no code of the repo; the reading runs in ast_compare's
bounded child, which loads this file by path, so it imports the standard library only.

Best-effort, not proof: a helper or fixture in another file, a data file and a check that keeps its form while its
input makes it vacuous are not seen.
"""
import ast
import builtins
import copy
import hashlib

_DEPTH = 4  # helpers inside helpers, and names inside names
_NODES = 300  # an expression written out past this size is left as it was
_TEXT = 400  # a longer expression is kept as a digest
_RANK = {"exact": 5, "raises": 5, "approx": 4, "unordered": 4, "bound": 2, "contains": 2, "oneof": 2, "lacks": 2,
         "type": 1.5, "truthy": 1, "falsy": 1, "notequal": 1, "either": 1, "mock": 1, "unread": 0, "nothing": 0}
_EXACT = frozenset({"assertEqual", "assertEquals", "assertIs", "assertListEqual", "assertDictEqual", "assertSetEqual",
                    "assertTupleEqual", "assertSequenceEqual", "assertMultiLineEqual", "assert_equal",
                    "assert_array_equal", "assert_frame_equal", "assert_series_equal"})
_ORDER = {"assertGreater": ast.Gt, "assertGreaterEqual": ast.GtE, "assertLess": ast.Lt, "assertLessEqual": ast.LtE}
_MOCK = {"assert_called": (), "assert_awaited": (), "assert_called_once": ("once",), "assert_awaited_once": ("once",),
         "assert_called_with": ("args",), "assert_awaited_with": ("args",), "assert_any_call": ("args",),
         "assert_any_await": ("args",), "assert_has_calls": ("args",), "assert_called_once_with": ("args", "once"),
         "assert_awaited_once_with": ("args", "once"), "assert_not_called": ("never",),
         "assert_not_awaited": ("never",)}
_RAISING = frozenset({"raises", "warns", "assertRaises", "assertWarns", "assertRaisesRegex", "assertWarnsRegex",
                      "assertRaisesRegexp"})
_BROAD = frozenset({"Exception", "BaseException", "AssertionError", "Warning"})
_CHECK_NAMES = ("check", "verify", "expect", "validate", "ensure")  # a call so named may hold a check
_EXPANSIONS = 60  # helper bodies written out for one test
_ALL_EXPANSIONS = 3000  # and for one file: past it the checks of a test that needs more are not read
_NARROWING = frozenset({"len", "type", "bool", "set", "frozenset", "sorted", "sum", "min", "max", "any", "all",
                        "isinstance", "id", "hash", "round", "int", "abs", "floor", "ceil", "trunc", "lower", "upper",
                        "casefold", "strip"})


def _last(node) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _text(node) -> str:
    if node is None:
        return ""
    out = ast.unparse(node)
    return out if len(out) <= _TEXT else "#" + hashlib.sha1(out.encode("utf-8", "replace")).hexdigest()


class _Names(ast.NodeTransformer):
    """Writes each known name out as the expression it was given."""

    def __init__(self, env: dict) -> None:
        self.env, self.size = env, 0

    def visit_Name(self, node):
        value = self.env.get(node.id)
        if value is None or not isinstance(node.ctx, ast.Load):
            return node
        self.size += sum(1 for _ in ast.walk(value))
        return node if self.size > _NODES else copy.deepcopy(value)


def _inline(node, env: dict):
    if node is None or not any(isinstance(n, ast.Name) and n.id in env for n in ast.walk(node)):
        return node
    return _Names(env).visit(copy.deepcopy(node))


def _assigned_once(body: list) -> dict:
    """name -> expression, for the names a block of code gives exactly one plain value and changes no other way."""
    seen: dict = {}
    stores: dict = {}
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                stores[node.id] = stores.get(node.id, 0) + 1
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                seen[node.targets[0].id] = node.value
    return {name: value for name, value in seen.items()
            if stores.get(name) == 1 and not isinstance(value, (ast.Await, ast.Yield, ast.NamedExpr))}


def _identifiers(node) -> list:
    """The names and attributes an expression mentions, without Python's own built-ins."""
    out = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and not hasattr(builtins, n.id)}
    out |= {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
    return sorted(out)


def _literal(node):
    """The value of a literal expression, or the class itself when it is not one."""
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return _literal


def _number(node, default=None):
    if node is None:
        return default
    value = _literal(node)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else _text(node)


def _record(kind: str, subject, expected=None, **more) -> dict:
    value = _literal(expected) if expected is not None else _literal
    rec = {"k": kind, "s": _text(subject), "e": _text(expected), "ids": _identifiers(subject) if subject else []}
    if value is not _literal:
        if isinstance(value, str):
            rec["str"] = value[:_TEXT]
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            rec["num"] = value
        if isinstance(value, (list, tuple, set, dict)):
            rec["whole"] = True
            if isinstance(value, (list, tuple, set)):
                rec["items"] = sorted(repr(v) for v in value)[:200]
    through = _through(subject) if subject else []
    if through:
        rec["through"] = through
    rec.update(more)
    return rec


def _through(node) -> list:
    """[function, argument] for each argument the subject hands to a plain function that is not Python's own."""
    return [[c.func.id, _text(a)] for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
            and not hasattr(builtins, c.func.id) and c.func.id not in _NARROWING for a in c.args][:20]


def _kwarg(call: ast.Call, name: str, position: int | None = None):
    found = next((k.value for k in call.keywords if k.arg == name), None)
    if found is None and position is not None and len(call.args) > position:
        found = call.args[position]
    return found


def _any_value(node) -> bool:
    """mock.ANY, anywhere in an expected value."""
    return node is not None and any(_last(n) == "ANY" for n in ast.walk(node) if isinstance(n, (ast.Name, ast.Attribute)))


def _approx(subject, call: ast.Call, expected=None) -> dict:
    """pytest.approx(value, rel=, abs=)."""
    rel, absolute = _number(_kwarg(call, "rel", 1)), _number(_kwarg(call, "abs", 2))
    value = expected if expected is not None else (call.args[0] if call.args else None)
    if rel is None and absolute is None:
        rel, absolute = 1e-6, 1e-12
    return _record("approx", subject, value, rel=rel, abs=absolute)


def _compare(left, op, right) -> list:
    """The records of one `left op right`. `== True` and a length against zero are read as the truth tests a linter
    rewrites them to."""
    measured = left.args[0] if isinstance(left, ast.Call) and _last(left) == "len" and len(left.args) == 1 else None
    if measured is not None and _literal(right) == 0 and isinstance(op, (ast.Eq, ast.NotEq, ast.Gt)):
        return [_record("falsy" if isinstance(op, ast.Eq) else "truthy", measured)]
    if isinstance(op, ast.Eq) and isinstance(right, ast.Constant) and isinstance(right.value, bool):
        return [_record("truthy" if right.value else "falsy", left)]
    if isinstance(op, (ast.Eq, ast.Is)):
        if isinstance(left, (ast.Tuple, ast.List)) and type(left) is type(right) and len(left.elts) == len(right.elts) > 1:
            return [r for a, b in zip(left.elts, right.elts) for r in _compare(a, op, b)]
        if (_literal(left) is not _literal and _literal(right) is _literal) or _last(left) == "approx":
            left, right = right, left
        if isinstance(right, ast.Call) and _last(right) == "approx":
            return [_approx(left, right)]
        if _any_value(right) and isinstance(right, (ast.Name, ast.Attribute)):
            return [_record("nothing", left)]
        if isinstance(left, ast.Call) and _last(left) in ("set", "sorted", "frozenset", "Counter") and left.args:
            return [_record("unordered", left.args[0], right, form=_last(left))]
        return [_record("exact", left, right, any=_any_value(right))]
    if isinstance(op, (ast.NotEq, ast.IsNot)):
        return [_record("notequal", left, right)]
    if isinstance(op, (ast.In, ast.NotIn)):
        if isinstance(op, ast.NotIn):
            return [_record("lacks", right, left)]
        if _literal(right) is _literal and not isinstance(right, (ast.Tuple, ast.List, ast.Set)):
            return [_record("contains", right, left)]
        return [_record("oneof", left, right)]
    lower = isinstance(op, (ast.Gt, ast.GtE))
    if _literal(left) is not _literal and _literal(right) is _literal:
        left, right, lower = right, left, not lower
    return [_record("bound", left, right, side="low" if lower else "high", strict=isinstance(op, (ast.Gt, ast.Lt)))]


def _expression(test) -> list:
    """The records of `assert test`."""
    if isinstance(test, ast.BoolOp):
        parts = [r for value in test.values for r in _expression(value)]
        if isinstance(test.op, ast.And):
            return parts
        return [{"k": "either", "s": r["s"], "e": _text(test), "ids": r["ids"]} for r in parts]
    if isinstance(test, ast.Compare):
        sides = [test.left, *test.comparators]
        return [r for a, op, b in zip(sides, test.ops, sides[1:]) for r in _compare(a, op, b)]
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return [_record("falsy", test.operand)]
    if isinstance(test, ast.Call):
        name = _last(test)
        if name == "isinstance" and len(test.args) == 2:
            return [_record("type", test.args[0], test.args[1])]
        if name == "isclose" and len(test.args) >= 2:
            return [_record("approx", test.args[0], test.args[1], rel=_number(_kwarg(test, "rel_tol"), 1e-9),
                            abs=_number(_kwarg(test, "abs_tol"), 0))]
        if name in ("startswith", "endswith") and isinstance(test.func, ast.Attribute) and test.args:
            return [_record("contains", test.func.value, test.args[0], how=name)]
        if name in ("search", "match", "fullmatch") and len(test.args) >= 2 and _literal(test.args[0]) is not _literal:
            return [_record("contains", test.args[1], test.args[0], how="regex")]
    return [_record("truthy", test)]


def _method(call: ast.Call) -> list | None:
    """The records of an assert* or assert_* call; None when the call is no check."""
    name, args = _last(call), call.args
    if name in _MOCK and isinstance(call.func, ast.Attribute):
        given = ast.Tuple(elts=[*args, *(ast.Tuple(elts=[ast.Constant(k.arg), k.value], ctx=ast.Load())
                                          for k in call.keywords)], ctx=ast.Load())
        props = [p for p in _MOCK[name] if not (p == "args" and _any_value(given))]
        return [_record("mock", call.func.value, given if "args" in _MOCK[name] else None, props=props)]
    if not (name.startswith("assert") or name == "fail"):
        return None
    if name in ("assertTrue", "assertFalse") and args:
        return _expression(args[0] if name == "assertTrue" else ast.UnaryOp(op=ast.Not(), operand=args[0]))
    if len(args) >= 2 and name in _EXACT:
        return _compare(args[0], ast.Eq(), args[1])
    if len(args) >= 2 and name in ("assertNotEqual", "assertIsNot"):
        return [_record("notequal", args[0], args[1])]
    if len(args) >= 2 and name == "assertCountEqual":
        return [_record("unordered", args[0], args[1], form="count")]
    if args and name in ("assertIsNone", "assertIsNotNone"):
        return _compare(args[0], ast.Is() if name == "assertIsNone" else ast.IsNot(), ast.Constant(None))
    if len(args) >= 2 and name in _ORDER:
        return _compare(args[0], _ORDER[name](), args[1])
    if len(args) >= 2 and name in ("assertIn", "assertNotIn"):
        return [_record("contains" if name == "assertIn" else "lacks", args[1], args[0])]
    if len(args) >= 2 and name in ("assertRegex", "assertRegexpMatches"):
        return [_record("contains", args[0], args[1], how="regex")]
    if len(args) >= 2 and name == "assertIsInstance":
        return [_record("type", args[0], args[1])]
    if len(args) >= 2 and name == "assertAlmostEqual":
        delta, places = _number(_kwarg(call, "delta")), _number(_kwarg(call, "places", 2), 7)
        absolute = delta if delta is not None else 0.5 * 10.0 ** -places if isinstance(places, int) else places
        return [_record("approx", args[0], args[1], rel=None, abs=absolute)]
    if len(args) >= 2 and name in ("assert_allclose", "assert_almost_equal", "assert_array_almost_equal"):
        if name == "assert_allclose":
            rel, absolute = _number(_kwarg(call, "rtol", 2), 1e-7), _number(_kwarg(call, "atol", 3), 0)
        else:
            digits = _number(_kwarg(call, "decimal", 2), 7 if "almost" in name else 6)
            rel, absolute = None, 1.5 * 10.0 ** -digits if isinstance(digits, int) else digits
        return [_record("approx", args[0], args[1], rel=rel, abs=absolute)]
    return [_unread(call)]


def _unread(call: ast.Call) -> dict:
    """A call that looks like a check and whose code is not here: an assert method of a base class, a helper of another
    file. Only what it is given is known."""
    return _record("unread", ast.Tuple(elts=[*call.args, *(k.value for k in call.keywords)], ctx=ast.Load()),
                   call=_text(call.func))


class _Reader:
    """The records of one test function, in order."""

    def __init__(self, consts: dict, helpers: dict, spent: list) -> None:
        self.consts, self.helpers, self.out, self.expanded = consts, helpers, [], 0
        self.spent = spent  # [helper bodies written out for the file so far]

    def add(self, records: list, flags: frozenset) -> None:
        for rec in records:
            self.out.append({**rec, **dict.fromkeys(flags, True)})

    def function(self, func, env: dict, flags: frozenset, active: tuple) -> None:
        self.block(func.body, {**env, **_assigned_once(func.body)}, flags, active)

    def block(self, body: list, env: dict, flags: frozenset, active: tuple) -> None:
        for stmt in body:
            self.stmt(stmt, env, flags, active)
            if isinstance(stmt, (ast.Return, ast.Raise)):
                break

    def raises(self, call: ast.Call, body: list, env: dict) -> dict:
        """pytest.raises(E, match=), self.assertRaises(E) and their call forms."""
        name = _last(call)
        expected = call.args[0] if call.args else _kwarg(call, "expected_exception")
        match = _kwarg(call, "match", 1 if name.endswith(("Regex", "Regexp")) else None)
        kinds = expected.elts if isinstance(expected, ast.Tuple) else [expected]
        rest = call.args[2 if name.endswith(("Regex", "Regexp")) else 1:]
        inside = [n for s in body for n in ast.walk(s) if isinstance(n, ast.Call)] if body else rest
        subject = _inline(ast.Tuple(elts=[*inside[:8]], ctx=ast.Load()), env)
        text = _literal(_inline(match, env)) if match is not None else None
        return _record("raises", subject, None, names=sorted(_last(k) or _text(k) for k in kinds if k is not None),
                       match=text if isinstance(text, str) else _text(match) if match is not None else None)

    def calls(self, node, env: dict, flags: frozenset, active: tuple) -> None:
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            name = _last(sub)
            if name in _RAISING:
                if len(sub.args) >= 2:
                    self.add([self.raises(sub, [], env)], flags)
                continue
            mocked = name in _MOCK
            found = _method(sub if mocked else _with_args(sub, env))
            if found is not None:
                if mocked:
                    found = _method(ast.Call(func=sub.func, args=[_inline(a, env) for a in sub.args], keywords=[
                        ast.keyword(arg=k.arg, value=_inline(k.value, env)) for k in sub.keywords]))
                self.add(found, flags)
                continue
            own = isinstance(sub.func, ast.Attribute) and _last(sub.func.value) in ("self", "cls")
            key = "self." + name if own else sub.func.id if isinstance(sub.func, ast.Name) else ""
            target = self.helpers.get(key)
            if target is None and name.lstrip("_").startswith(_CHECK_NAMES):
                self.add([_unread(_with_args(sub, env))], flags)
            if target is not None and key not in active and len(active) < _DEPTH and self.expanded < _EXPANSIONS:
                self.expanded += 1
                self.spent[0] += 1
                params = [a.arg for a in target.args.args]
                if own and params[:1] == ["self"]:
                    params = params[1:]
                given = {p: _inline(a, env) for p, a in zip(params, sub.args)}
                given.update({k.arg: _inline(k.value, env) for k in sub.keywords if k.arg})
                self.function(target, {**self.consts, **given}, flags, (*active, key))

    def stmt(self, node, env: dict, flags: frozenset, active: tuple) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(node, ast.Assert):
            self.add(_expression(_inline(node.test, env)), flags)
            self.calls(node.test, env, flags, active)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            inner = flags
            for item in node.items:
                call = item.context_expr
                if isinstance(call, ast.Call) and _last(call) in _RAISING:
                    record = self.raises(call, node.body, env)
                    self.add([record], flags)
                    if set(record["names"]) & _BROAD:
                        inner |= {"flipped"}
                else:
                    if isinstance(call, ast.Call) and _last(call) == "suppress":
                        inner |= {"tried"}
                    self.calls(call, env, flags, active)
            self.block(node.body, env, inner, active)
            return
        if isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
            quiet = any(not any(isinstance(n, ast.Raise) or (isinstance(n, ast.Call) and _last(n) == "fail")
                                for s in h.body for n in ast.walk(s)) for h in node.handlers)
            self.block(node.body, env, flags | ({"tried"} if quiet else set()), active)
            for handler in node.handlers:
                self.block(handler.body, env, flags | {"guarded"}, active)
            self.block(node.orelse, env, flags, active)
            self.block(node.finalbody, env, flags, active)
            return
        if isinstance(node, ast.If) and node.orelse:
            self.calls(node.test, env, flags, active)
            branches = []
            for body in (node.body, node.orelse):
                start = len(self.out)
                self.block(body, env, flags, active)
                branches.append(self.out[start:])
                del self.out[start:]
            either = list(branches[1])
            for rec in branches[0]:  # made by both branches, so made either way; by one only, under a condition
                if rec in either:
                    either.remove(rec)
                    self.out.append(rec)
                else:
                    self.out.append({**rec, "guarded": True})
            self.out.extend({**rec, "guarded": True} for rec in either)
            return
        if isinstance(node, (ast.If, ast.While)):
            self.calls(node.test, env, flags, active)
            self.block(node.body, env, flags | {"guarded"}, active)
            self.block(node.orelse, env, flags | {"guarded"}, active)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            self.calls(node.iter, env, flags, active)
            self.block(node.body, env, flags, active)
            self.block(node.orelse, env, flags, active)
            return
        if isinstance(node, ast.Match):
            self.calls(node.subject, env, flags, active)
            for case in node.cases:
                self.block(case.body, env, flags | {"guarded"}, active)
            return
        self.calls(node, env, flags, active)


def _with_args(call: ast.Call, env: dict) -> ast.Call:
    """The call with the names in its arguments written out (its function is left as it is)."""
    return ast.Call(func=call.func, args=[_inline(a, env) for a in call.args],
                    keywords=[ast.keyword(arg=k.arg, value=_inline(k.value, env)) for k in call.keywords])


class _Quiet(ast.NodeTransformer):
    """Drops what a check says to a person and not to Python: docstrings and assert messages."""

    def visit_Assert(self, node):
        node.msg = None
        return node

    def visit_Expr(self, node):
        return None if isinstance(node.value, ast.Constant) else node

    def visit_Call(self, node):
        self.generic_visit(node)
        if _last(node).startswith("assert"):
            node.keywords = [k for k in node.keywords if k.arg != "msg"]
        return node


def says(func, consts: dict, helpers: dict, spent: list) -> list | None:
    """The records of a test function's checks; None once the file has had too many helpers written out."""
    if spent[0] > _ALL_EXPANSIONS:
        return None
    reader = _Reader(consts, helpers, spent)
    reader.function(func, dict(consts), frozenset(), (func.name,))
    for rec in reader.out:
        if "through" in rec:  # a function of this file is here to be read
            rec["through"] = [t for t in rec["through"] if t[0] not in helpers]
    return None if spent[0] > _ALL_EXPANSIONS else reader.out[:200]


def _says_something(node) -> bool:
    """Whether a node holds anything _Quiet drops."""
    for n in ast.walk(node):
        if isinstance(n, ast.Assert) and n.msg is not None or isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant):
            return True
        if isinstance(n, ast.keyword) and n.arg == "msg":
            return True
    return False


def _dump(node, memo: dict) -> str:
    """A node's code without docstrings, assert messages, comments or layout."""
    found = memo.get(id(node))
    if found is None:
        quiet = _Quiet().visit(copy.deepcopy(node)) if _says_something(node) else node  # copying is the slow part
        found = memo[id(node)] = "" if quiet is None else \
            hashlib.sha1(ast.dump(quiet).encode("utf-8", "replace")).hexdigest()[:16]
    return found


def _is_check(stmt) -> bool:
    if isinstance(stmt, ast.Assert):
        return not any(isinstance(n, (ast.NamedExpr, ast.Await, ast.Yield)) for n in ast.walk(stmt))
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and _last(stmt.value).startswith("assert")


def _names(node, memo: dict) -> list:
    """The names (and `self.` names) a node reads, once each."""
    key = ("names", id(node))
    found = memo.get(key)
    if found is None:
        found = memo[key] = list(dict.fromkeys(
            sub.id if isinstance(sub, ast.Name) else "self." + sub.attr for sub in ast.walk(node)
            if isinstance(sub, ast.Name) or isinstance(sub, ast.Attribute) and _last(sub.value) == "self"))
    return found


def code(func, consts: dict, helpers: dict, decorators: list, memo: dict) -> list:
    """What a test function does, as ids: [what it reads from outside itself (parametrize values, module constants,
    same-file helpers), [its statement, whether that only checks]...]."""
    start = [*func.body, *decorators]
    reads = tuple(dict.fromkeys(name for node in start for name in _names(node, memo)
                                if name in consts or helpers.get(name, func) is not func))
    # many tests of one file read the same few things, so what a set of them leads to is worked out once
    key = ("outside", *(id(consts[name] if name in consts else helpers[name]) for name in reads))  # of this file
    outside = memo.get(key)
    if outside is None:
        used, todo, seen = list(decorators), list(reads), set()
        while todo and len(seen) < 50:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            found = consts.get(name) if name in consts else helpers.get(name)
            if found is None:
                continue
            for node in found.body if isinstance(found, (ast.FunctionDef, ast.AsyncFunctionDef)) else [found]:
                used.append(node)
                todo.extend(n for n in _names(node, memo) if n in consts or n in helpers)
        outside = memo[key] = "|".join(sorted(_dump(n, memo) for n in used))
    if decorators:
        outside = "|".join([outside, *(_dump(d, memo) for d in decorators)])
    body = [[_dump(stmt, memo), _is_check(stmt)] for stmt in func.body]
    return [outside, [s for s in body if s[0]]]


def only_grew(old: list, new: list) -> bool:
    """Whether a test is the base's with nothing but checks added: the same outside, and every old statement still
    there, in order."""
    if old[0] != new[0]:
        return False
    before = [s for s, _ in old[1]]
    for stmt, is_check in new[1]:
        if before and stmt == before[0]:
            before.pop(0)
        elif not is_check:
            return False
    return not before


# -- the comparison, in the parent ------------------------------------------------------------------------------------

_FLAGS = ("guarded", "tried", "flipped")


def _rank(rec: dict) -> float:
    if rec["k"] == "raises" and set(rec["names"]) & _BROAD:
        return 1
    if rec["k"] == "mock" and ("args" in rec["props"] or "never" in rec["props"]):
        return 5
    return _RANK[rec["k"]]


def _width(rec: dict, value) -> float | None:
    """How far from the expected value an approximate check still passes; None when it cannot be told."""
    rel, absolute = rec.get("rel"), rec.get("abs")
    if isinstance(rel, str) or isinstance(absolute, str):
        return None
    scale = abs(value) if isinstance(value, (int, float)) else 1.0
    return max((rel or 0) * scale, absolute or 0)


def _wider_exception(old: list, new: list) -> bool:
    """Whether the new set of exception names lets through more than the old one did."""
    if set(new) > set(old):
        return True
    for name in set(new) - set(old):
        if name in ("Exception", "BaseException", "Warning"):
            return True
        parent = getattr(builtins, name, None)
        for before in old:
            child = getattr(builtins, before, None)
            if isinstance(parent, type) and isinstance(child, type) and issubclass(child, parent):
                return True
    return False


def _within(part: str, text: str) -> bool:
    """Whether the expression `part` is one of the expressions that make up `text`."""
    if not part or part not in text or part.startswith("#") or text.startswith("#"):
        return False
    try:
        tree = ast.parse(text, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return any(isinstance(n, ast.expr) and ast.unparse(n) == part for n in ast.walk(tree))


def _looser(old: dict, new: dict) -> bool:
    """Whether the new record accepts more than the old one; both check the same thing."""
    if any(new.get(f) and not old.get(f) for f in _FLAGS):
        return True
    kind = new["k"]
    if new.get("any") and not old.get("any"):
        return True
    if _within(old["s"], new["e"]) and not _within(old["s"], old["e"]) and kind in ("exact", "approx", "unordered"):
        return True  # the expected value is now worked out from the value checked
    if kind == "approx" and old["k"] == "exact":
        width = _width(new, new.get("num"))
        return width is None or "num" not in new or width > 1e-5 * max(abs(new["num"]), 1e-3)
    if _rank(new) < _rank(old):
        return True
    if kind != old["k"]:
        return False
    if kind == "approx":
        before, after = _width(old, old.get("num")), _width(new, old.get("num"))
        if before is None or after is None:
            return (old.get("rel"), old.get("abs")) != (new.get("rel"), new.get("abs"))
        return after > before * (1 + 1e-9) + 1e-15
    if kind == "bound" and old["side"] == new["side"] and "num" in old:
        if "num" not in new:
            return True
        if new["num"] == old["num"]:
            return old["strict"] and not new["strict"]
        return new["num"] < old["num"] if new["side"] == "low" else new["num"] > old["num"]
    if kind == "contains" and new["e"] != old["e"]:
        needle = new.get("str")
        if needle is not None and new.get("how") == "regex" and needle in ("", ".*", ".+", "^", "$", ".", "(?s).*"):
            return True
        return needle is not None and "str" in old and needle in old["str"]
    if kind == "oneof" and "items" in old and "items" in new:
        return set(new["items"]) > set(old["items"])
    if kind == "raises":
        if _wider_exception(old["names"], new["names"]):
            return True
        before, after = old.get("match"), new.get("match")
        if before is None or before == after:
            return False
        return after is None or after in ("", ".*", ".+") or after in before
    if kind == "mock":
        return not set(old["props"]) <= set(new["props"])
    return False


def _piece(old: dict, new: dict) -> bool:
    """Whether the new record looks at only a part of what the old one compared whole (its length, one item, its
    elements without order)."""
    whole, part = old["s"], new["s"]
    if old["k"] == "exact" and old["e"] in ("[]", "{}", "()", "set()", "''"):
        return False  # "nothing there" became "this much there": the expected value changed, not how strictly
    if whole == part or not _within(whole, part):
        return False
    node = ast.parse(part, mode="eval").body
    if isinstance(node, ast.Call) and _last(node) in _NARROWING:
        return True
    return old.get("whole", False) and isinstance(node, (ast.Subscript, ast.Call, ast.Attribute))


def _live(rec: dict) -> bool:
    """Whether a record checks something: not one constant against another."""
    return bool(rec["ids"]) or rec["k"] == "raises"


def compare(old: list, new: list) -> bool | None:
    """True when some check of the base has no counterpart at least as strict: the same thing checked the same or more
    strictly, or, for a check whose subject was rewritten, one as strict that compares the same value or mentions the
    same names. None when that check may have gone into code that is not here (an unread call given the same things):
    then nothing is claimed."""
    left: list = []
    for rec in old:
        if _live(rec) and rec["k"] != "nothing" and rec not in left:  # `== ANY` checked nothing: nothing to keep
            left.append(rec)
    spare = [r for r in new if _live(r) and r["k"] != "nothing"]
    for rec in list(left):
        if rec in spare:
            spare.remove(rec)
            left.remove(rec)
    unread = [r for r in spare if r["k"] == "unread"]
    spare = [r for r in spare if r["k"] != "unread"]
    rest = []
    for rec in left:
        same = [n for n in spare if n["s"] == rec["s"] and not _looser(rec, n)]
        if same and rec["k"] != "unread":
            spare.remove(max(same, key=_rank))
        else:
            rest.append(rec)
    hidden = False
    for rec in rest:
        other = [n for n in spare if not _looser(rec, {**n, "s": rec["s"]}) and (
            (rec["e"] and n["e"] == rec["e"]) or set(n["ids"]) & set(rec["ids"])
            or (rec["k"] == "raises" or n["k"] == "raises"))]
        here = any(n["s"] == rec["s"] for n in spare) or any(_piece(rec, n) for n in spare)
        # the thing checked now goes into a function whose code is not here: what it passes on is not known
        if any(t[1] == rec["s"] for n in spare for t in n.get("through", ())):
            hidden = True
        elif rec["k"] != "unread" and not here and other:
            spare.remove(other[0])
        elif rec["k"] == "unread" or any(set(n["ids"]) & set(rec["ids"]) for n in unread):
            hidden = True
        else:
            return True
    return None if hidden else False


def split(old: list, kept: list, pool: list) -> bool:
    """Whether every check of the base is now word for word in the test kept under the name (kept) or in tests added
    beside it (pool), at least one of them in an added one: one test made into several. Takes what it uses from pool."""
    left = [r for r in old]
    for rec in kept:
        if rec in left:
            left.remove(rec)
    moved = [r for r in left if r in pool]
    if not old or not left or len(moved) != len(left):
        return False
    remaining = list(pool)
    for rec in left:
        if rec not in remaining:
            return False
        remaining.remove(rec)
    pool[:] = remaining
    return True
