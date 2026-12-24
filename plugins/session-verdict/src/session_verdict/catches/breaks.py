"""The ways to break what a test runs, strongest first, each as a whole new source for one file."""
from __future__ import annotations

import ast
import copy
from dataclasses import dataclass

from .find import functions, parse

_RAISE = 'raise type("SessionVerdictBreak", (Exception,), {})()'
_TURNED = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt,
           ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn, ast.NotIn: ast.In}


@dataclass(frozen=True)
class Break:
    """One change to one file: kind, what a person reads, the file and its new source."""

    kind: str  # nothing, raise, compare, constant, statement, value
    what: str
    path: str
    source: bytes


class _Source:
    """A file as bytes, with node positions turned into byte offsets."""

    def __init__(self, data: bytes):
        self.data = data
        self.starts = [0]
        for line in data.splitlines(keepends=True):
            self.starts.append(self.starts[-1] + len(line))

    def at(self, line: int, col: int) -> int:
        return self.starts[line - 1] + col

    def span(self, node) -> tuple[int, int]:
        return self.at(node.lineno, node.col_offset), self.at(node.end_lineno, node.end_col_offset)

    def put(self, start: int, end: int, text: str) -> bytes | None:
        """The source with a span replaced, or None when the result does not compile."""
        made = self.data[:start] + text.encode("utf-8") + self.data[end:]
        try:
            compile(made, "<broken>", "exec", dont_inherit=True)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return None
        return None if made == self.data else made

    def segment(self, node) -> str:
        start, end = self.span(node)
        return self.data[start:end].decode("utf-8", errors="replace")


def _short(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= 60 else line[:57] + "..."


def _docstring(node) -> bool:
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def _body(func) -> list:
    return func.body[1:] if func.body and _docstring(func.body[0]) else func.body


def _empty(body: list) -> bool:
    return all(isinstance(n, ast.Pass) or _docstring(n)
               or isinstance(n, ast.Return) and (n.value is None or getattr(n.value, "value", 0) is None)
               or isinstance(n, ast.Expr) and getattr(n.value, "value", 0) is Ellipsis for n in body)


def _whole(src: _Source, func, kind: str) -> Break | None:
    """The body replaced: the function gives nothing back, or raises."""
    body = _body(func)
    if not body or _empty(body):
        return None
    first = body[0]
    start = src.at(first.lineno, first.col_offset)
    decorators = getattr(first, "decorator_list", None)
    if decorators:
        line = src.starts[decorators[0].lineno - 1]
        start = line + first.col_offset
    end = src.span(body[-1])[1]
    if kind == "raise":
        text, what = _RAISE, "raises"
    else:
        yields = any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(func))
        indent = " " * first.col_offset
        on_own_line = not src.data[src.starts[first.lineno - 1]:src.at(first.lineno, first.col_offset)].strip()
        if yields and not on_own_line:
            return None
        text, what = (f"return\n{indent}yield" if yields else "return None"), "returns nothing"
    made = src.put(start, end, text)
    return None if made is None else Break(kind, f"`{func.name}()` {what}", "", made)


def _own_nodes(func):
    """Every node of a function's body, without the functions and classes nested in it."""
    stack = list(_body(func))
    while stack:
        node = stack.pop(0)
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.JoinedStr)):
            stack = list(ast.iter_child_nodes(node)) + stack


def _other_constant(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value + 1
    if isinstance(value, str):
        return "" if value else "broken"
    if isinstance(value, bytes):
        return b"" if value else b"broken"
    return None


def _inside(src: _Source, func, name: str, lines: set) -> dict[str, list[Break]]:
    """Turned comparisons, changed constants and left-out statements on lines the test ran."""
    found: dict[str, list[Break]] = {"compare": [], "constant": [], "statement": []}
    for node in _own_nodes(func):
        if not hasattr(node, "lineno") or not lines.intersection(range(node.lineno, node.end_lineno + 1)):
            continue
        if isinstance(node, ast.Compare) and type(node.ops[0]) in _TURNED:
            turned = copy.deepcopy(node)
            turned.ops[0] = _TURNED[type(node.ops[0])]()
            new = ast.unparse(turned)
            made = src.put(*src.span(node), f"({new})")
            if made is not None:
                what = f"`{_short(src.segment(node))}` in `{name}()` becomes `{_short(new)}`"
                found["compare"].append(Break("compare", what, "", made))
        elif isinstance(node, ast.Constant) and (new := _other_constant(node.value)) is not None:
            made = src.put(*src.span(node), repr(new))
            if made is not None:
                what = f"`{_short(src.segment(node))}` in `{name}()` becomes `{_short(repr(new))}`"
                found["constant"].append(Break("constant", what, "", made))
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)) and node.lineno in lines \
                or isinstance(node, ast.Expr) and node.lineno in lines and not _docstring(node) \
                and isinstance(node.value, (ast.Call, ast.Await)):
            made = src.put(*src.span(node), "pass")
            if made is not None:
                what = f"the line `{_short(src.segment(node))}` in `{name}()` is left out"
                found["statement"].append(Break("statement", what, "", made))
    return found


def _values(src: _Source, tree: ast.Module, names: set) -> list[Break]:
    """Module-level and class-level values the test takes from this module, given another value."""
    found = []
    holders = [tree, *(n for n in tree.body if isinstance(n, ast.ClassDef))]
    for node in (n for holder in holders for n in holder.body):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        named = [t.id for t in targets if isinstance(t, ast.Name) and t.id in names and t.id != "__all__"]
        if not named:
            continue
        value = node.value
        new = _other_constant(value.value) if isinstance(value, ast.Constant) else None
        made = src.put(*src.span(value), "None" if new is None else repr(new))
        if made is not None:
            found.append(Break("value", f"`{named[0]}` is given another value", "", made))
    return found


def _placed(found: Break, path: str) -> Break:
    return Break(found.kind, found.what, path, found.source)


def candidates(ran: list, modules: list, read, changed: set, names: set, values_of: set,
               read_first: set, limits: dict) -> tuple[list, bool]:
    """(breaks in the order to try them, whether any function of the code ran).

    `ran` is (phase, path, line) in the order first run; `modules` the repository's modules the test loaded; `read`
    gives a file's bytes; `changed` the (path, function) pairs changed since the base; `names` what the test names;
    `values_of` the (module, name) pairs it imports; `read_first` the names its checks read.
    """
    lines: dict[str, dict[int, tuple[int, int]]] = {}
    for order, (phase, path, line) in enumerate(ran):
        at = (0 if phase == "c" else 1, order)
        if line not in (table := lines.setdefault(path, {})) or at < table[line]:
            table[line] = at
    sources: dict[str, tuple] = {}

    def load(path):
        if path not in sources:
            data = read(path)
            tree = parse(data)
            sources[path] = (_Source(data), tree) if tree is not None else None
        return sources[path]

    hit = []
    for path, table in lines.items():
        if load(path) is None:
            continue
        found = list(functions(load(path)[1]))
        owner: dict[int, tuple] = {}
        for name, node in sorted(found, key=lambda f: f[1].lineno):  # an inner function takes its lines from the outer
            for line in range(node.body[0].lineno, node.end_lineno + 1):
                owner[line] = (name, node)
        mine: dict[str, tuple] = {}
        for line, at in table.items():
            if line in owner:
                name, node = owner[line]
                entry = mine.setdefault(name, (at, node, set()))
                mine[name] = (min(at, entry[0]), node, entry[2] | {line})
        for name, (at, node, ran_lines) in mine.items():
            called = node.name in names or (node.name == "__init__" and name.split(".")[-2:][0] in names)
            key = (node.name not in read_first, (path, name) not in changed, not called, at)
            hit.append((key, path, node, ran_lines))
    hit.sort(key=lambda h: h[0])

    nothing, raising, inner = [], [], []
    for _key, path, node, ran_lines in hit[: 4 * limits["max_functions"]]:
        src = load(path)[0]
        if (made := _whole(src, node, "nothing")) is not None:
            nothing.append(_placed(made, path))
        if (made := _whole(src, node, "raise")) is not None:
            raising.append(_placed(made, path))
        inside = _inside(src, node, node.name, ran_lines)
        inner.append([_placed(b, path) for kind in ("compare", "constant", "statement") for b in inside[kind]])
    values = []
    for path in modules:
        parts = path[:-3].split("/")
        stem = parts[-2] if parts[-1] == "__init__" and len(parts) > 1 else parts[-1]
        wanted = {name for module, name in values_of if module == stem}
        if wanted and load(path) is not None:
            values += [_placed(b, path) for b in _values(load(path)[0], load(path)[1], wanted)]

    most = limits["max_functions"]
    ordered = [*nothing[:1], *raising[:1], *values[:2], *nothing[1:most]]
    # then the smaller breaks, one function after another
    for rank in range(max(map(len, inner), default=0)):
        ordered += [made[rank] for made in inner[:most] if rank < len(made)]
    ordered += [*nothing[most:], *values[2:], *raising[1:]]
    return ordered, bool(hit)
