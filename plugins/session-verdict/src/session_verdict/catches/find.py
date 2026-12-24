"""Which tests were added or changed since a commit, and which functions of the code changed, by syntax tree."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from ..gitrepo import git, show_file, uncommitted
from .trace import is_source, is_test_file


@dataclass(frozen=True)
class Test:
    """One test function; parametrised cases are one test."""

    path: str
    cls: str | None
    name: str
    line: int
    unit: bool  # a method of a unittest.TestCase

    @property
    def shown(self) -> str:
        return f"{self.cls}.{self.name}" if self.cls else self.name


def parse(source: bytes | None) -> ast.Module | None:
    """The syntax tree of a file, or None."""
    if source is None:
        return None
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _is_case(cls: ast.ClassDef, classes: dict, seen=()) -> bool:
    for base in cls.bases:
        name = base.attr if isinstance(base, ast.Attribute) else base.id if isinstance(base, ast.Name) else ""
        if name.endswith("TestCase"):
            return True
        if name in classes and name not in seen and _is_case(classes[name], classes, (*seen, name)):
            return True
    return False


def tests_in(tree: ast.Module):
    """(class name, function node, is a TestCase method) for every test in a module."""
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            yield None, node, False
        elif isinstance(node, ast.ClassDef):
            unit = _is_case(node, classes)
            if not unit and (not node.name.startswith("Test")
                             or any(isinstance(n, ast.FunctionDef) and n.name == "__init__" for n in node.body)):
                continue
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name.startswith("test"):
                    yield node.name, sub, unit


def functions(tree: ast.Module):
    """(qualified name, node) for every function, nested ones included."""
    stack = [("", tree)]
    while stack:
        prefix, node = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield prefix + child.name, child
                stack.append((f"{prefix}{child.name}.", child))
            elif isinstance(child, ast.ClassDef):
                stack.append((f"{prefix}{child.name}.", child))
            elif isinstance(child, ast.stmt):
                stack.append((prefix, child))


def changed_files(top: Path, base: str) -> list[str]:
    """Paths that differ between the base commit and the working tree, untracked ones included."""
    diff = git(top, "diff", "--name-only", "-z", "--no-renames", "--no-relative", "--ignore-submodules=all", base, "--")
    found = {p for p in diff.split("\0") if p}
    found.update(path for letter, path in uncommitted(top) if letter == "?")
    return sorted(found)


def _read(tree_dir: Path, rel: str, cap: int) -> bytes | None:
    path = tree_dir / rel
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > cap:
            return None
        return path.read_bytes()
    except OSError:
        return None


def changes(top: Path, copy: Path, base: str, cap: int) -> tuple[list[Test], set[tuple[str, str]]]:
    """(tests added or changed since base, (file, function) pairs of the code that changed)."""
    paths = [p for p in changed_files(top, base) if p.endswith(".py")]
    old = {p: parse(show_file(top, base, p)) for p in paths}
    new = {p: parse(_read(copy, p, cap)) for p in paths}
    was_test, was_code = {}, {}
    for path, tree in old.items():
        if tree is None:
            continue
        for cls, node, _ in tests_in(tree):
            was_test[(path, cls, node.name)] = ast.dump(node)
        for name, node in functions(tree):
            was_code[(path, name)] = ast.dump(node)
    moved = {(key[2], dump) for key, dump in was_test.items()
             if new.get(key[0]) is None or key[1:] not in {(c, n.name) for c, n, _ in tests_in(new[key[0]])}}
    tests, code = [], set()
    for path, tree in new.items():
        if tree is None:
            continue
        if is_test_file(path.rsplit("/", 1)[-1]):
            for cls, node, unit in tests_in(tree):
                dump = ast.dump(node)
                if was_test.get((path, cls, node.name)) != dump and (node.name, dump) not in moved:
                    tests.append(Test(path, cls, node.name, node.lineno, unit))
        elif is_source(path):
            code.update((path, name) for name, node in functions(tree) if was_code.get((path, name)) != ast.dump(node))
    return sorted(tests, key=lambda t: (t.path, t.line)), code
