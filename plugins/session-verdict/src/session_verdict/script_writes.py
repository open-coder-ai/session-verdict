"""The files a Python program written out in a command opens to write: read from its syntax tree, never run."""
from __future__ import annotations

import ast
import os
import re
import warnings
from collections import Counter

_PYTHON = re.compile(r"(?:python|pypy)[0-9.]*")
_FLAGS = frozenset({"-I", "-O", "-OO", "-B", "-u", "-s", "-S", "-E"})
_MAX = 100_000
# a program is read in full only when it imports these, under their own names, and keeps to the rules below
_SAFE_IMPORTS = frozenset({"pathlib", "re", "textwrap", "json", "sys", "io"})
_IO_NAMES = frozenset({"open", "StringIO", "BytesIO"})
_UNSAFE_NAMES = frozenset({"eval", "exec", "compile", "__import__", "getattr", "setattr", "globals", "locals", "vars",
                           "breakpoint", "input"})
_UNSAFE_METHODS = frozenset({"rename", "unlink", "rmdir", "mkdir", "touch", "symlink_to", "hardlink_to", "link_to",
                             "chmod", "system", "popen", "modules", "meta_path", "path_hooks",
                             # modules the safe ones themselves import, reachable as attributes
                             "os", "_os", "sys", "codecs", "builtins"})
# these may stand only as the function of a direct call: handed on, renamed or stored, a write is no longer in sight
_ONLY_CALLED = frozenset({"open", "write_text", "write_bytes", "Path"})


def script_writes(argv: tuple[str, ...], stdin: str | None) -> tuple[list[str], bool]:
    """(the paths, as written, that the program opens to write; whether it writes nothing else).

    The program is the `-c` text, or the here-document a bare `python` or `python -` reads. Any other command,
    a script file included, gives ([], False).
    """
    code = _code(argv, stdin)
    if code is None or len(code) > _MAX:
        return [], False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
        reader = _Reader(tree)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return [], False
    return list(dict.fromkeys(reader.written)), reader.closed


def _code(argv: tuple[str, ...], stdin: str | None) -> str | None:
    """The program text a Python command runs, when the command holds it."""
    if not argv or not _PYTHON.fullmatch(os.path.basename(argv[0])):
        return None
    for i, arg in enumerate(argv[1:], 1):
        if arg == "-c":
            return argv[i + 1] if i + 1 < len(argv) else None
        if arg == "-":
            return stdin
        if arg not in _FLAGS:
            return None
    return stdin


def _bound(node: ast.AST) -> list[str]:
    """The names a node binds other than by storing to them: parameters, handlers, patterns, imports, definitions."""
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
        return [node.name] if node.name else []
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [a.asname or a.name.partition(".")[0] for a in node.names]
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    name = getattr(node, "name", None) if type(node).__name__ in ("MatchAs", "MatchStar") else \
        getattr(node, "rest", None) if type(node).__name__ == "MatchMapping" else None
    return [name] if name else []


class _Reader:
    """One walk of the tree: names bound once to a literal path, then every call that opens a path to write."""

    def __init__(self, tree: ast.Module):
        nodes = list(ast.walk(tree))
        stores = Counter(n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)))
        others = Counter(name for node in nodes for name in _bound(node))
        assigned = Counter(t.id for n in nodes if isinstance(n, ast.Assign) for t in n.targets
                           if isinstance(t, ast.Name))
        # a name that a plain assignment binds and anything else binds too may hold either
        self.closed = not any(others[name] or stores[name] > count for name, count in assigned.items())
        self.names: dict[str, str] = {}
        for node in sorted((n for n in nodes if isinstance(n, ast.Assign)), key=lambda n: n.lineno):
            target = node.targets[0]
            if len(node.targets) == 1 and isinstance(target, ast.Name) and stores[target.id] == 1 \
                    and not others[target.id]:
                path = self._path(node.value)
                if path is not None:
                    self.names[target.id] = path
        self.written: list[str] = []
        called = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
        for node in nodes:
            self._visit(node, id(node) in called)

    def _visit(self, node: ast.AST, called: bool) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self._import(node)
        elif isinstance(node, ast.Name):
            if node.id in _UNSAFE_NAMES or node.id.startswith("__builtins") or node.id in _ONLY_CALLED and not called:
                self.closed = False
        elif isinstance(node, ast.Attribute):
            of_io = isinstance(node.value, ast.Name) and node.value.id == "io" and node.attr not in _IO_NAMES
            if of_io or node.attr in _UNSAFE_METHODS or node.attr.startswith("__") \
                    or node.attr in _ONLY_CALLED and not called:
                self.closed = False
        elif isinstance(node, ast.Call):
            self._call(node)

    def _import(self, node: ast.Import | ast.ImportFrom) -> None:
        modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
        if any(m.partition(".")[0] not in _SAFE_IMPORTS or isinstance(node, ast.ImportFrom) and m == "io"
               for m in modules) or any(a.asname or a.name == "*" for a in node.names):
            self.closed = False

    def _call(self, node: ast.Call) -> None:
        func = node.func
        named = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if named in _ONLY_CALLED and (any(isinstance(a, ast.Starred) for a in node.args)
                                      or any(k.arg is None for k in node.keywords)):
            self.closed = False  # what a starred argument holds, such as a mode, is not in sight
        if isinstance(func, ast.Name) and func.id == "open":
            self._open(node.args[0] if node.args else None, _argument(node, 1, "mode"))
        elif isinstance(func, ast.Attribute) and func.attr in ("write_text", "write_bytes"):
            self._add(self._path(func.value))
        elif isinstance(func, ast.Attribute) and func.attr == "open":
            owner = self._path(func.value)
            if owner is not None:
                self._open(func.value, _argument(node, 0, "mode"))
            else:  # io.open, or an object the program does not name
                self._open(node.args[0] if node.args else None, _argument(node, 1, "mode"))
        elif isinstance(func, ast.Attribute) and func.attr == "replace" and len(node.args) == 1 and not node.keywords:
            self.closed = False  # Path.replace moves a file; str.replace takes two arguments

    def _open(self, target: ast.expr | None, mode: ast.expr | None) -> None:
        if mode is None:
            return
        if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
            self.closed = False
        elif set(mode.value) & set("wax+"):
            self._add(self._path(target) if target is not None else None)

    def _add(self, path: str | None) -> None:
        if path is None:
            self.closed = False
        else:
            self.written.append(path)

    def _path(self, node: ast.AST) -> str | None:
        """The literal path an expression is: a string, `Path("x")`, or a name bound once to one."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value or None
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords:
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "Path":
                return self._path(node.args[0])
        return None


def _argument(node: ast.Call, position: int, name: str) -> ast.expr | None:
    """A call's argument by position or keyword; None when it is not given."""
    if len(node.args) > position:
        return node.args[position]
    return next((k.value for k in node.keywords if k.arg == name), None)
