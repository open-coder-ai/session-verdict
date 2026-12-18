"""Copied into the re-run's folder as sitecustomize.py when the re-run uses the developer's installed environment.

It makes the repo's own code come from the clean copy: a path the installed environment holds that points into the real
repo (an editable install's .pth line, an `__editable__` finder's mapping) is pointed at the clean copy, those paths go
first, and at exit any module of the repo's own packages that was loaded from anywhere else is written to the leak file.
Standard library only; it must never stop the run, so every step is guarded.
"""
import atexit
import contextlib
import os
import sys


def _real(path):
    return os.path.normcase(os.path.realpath(path))


def _under(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _remap(value, real, tree, env_root):
    """The clean copy's path for a path inside the real repo (never one inside the environment itself)."""
    if not isinstance(value, str) or not value:
        return value
    probe = _real(value)
    if _under(probe, real) and not (env_root and _under(probe, env_root)):
        return os.path.join(tree, os.path.relpath(probe, real))
    return value


def _fix():
    real, tree = os.environ.get("SV_DEPS_REAL"), os.environ.get("SV_DEPS_TREE")
    if not real or not tree:
        return
    real, tree = _real(real), os.path.realpath(tree)
    env_root = os.environ.get("SV_DEPS_ENV")
    env_root = _real(env_root) if env_root else None
    first = []
    for i, entry in enumerate(list(sys.path)):
        new = _remap(entry, real, tree, env_root)
        if new != entry:
            sys.path[i] = new
            first.append(new)
    for new in reversed(first):  # the clean copy before an installed copy of the same package
        sys.path.remove(new)
        sys.path.insert(0, new)
    for rel in reversed([r for r in os.environ.get("SV_DEPS_ROOTS", "").split(os.pathsep) if r]):
        where = os.path.normpath(os.path.join(tree, rel))  # an installed copy of a repo package must not win
        if where in sys.path:
            sys.path.remove(where)
        sys.path.insert(0, where)
    src = os.path.join(tree, "src")
    if os.path.isdir(src) and src not in sys.path:
        sys.path.insert(0, src)
    for finder in list(sys.meta_path) + list(sys.path_hooks):
        module = sys.modules.get(getattr(finder, "__module__", ""))
        if module is None or not getattr(module, "__name__", "").startswith("__editable__"):
            continue
        mapping = getattr(module, "MAPPING", None)
        if isinstance(mapping, dict):
            for key, value in list(mapping.items()):
                mapping[key] = _remap(value, real, tree, env_root)
        spaces = getattr(module, "NAMESPACES", None)
        if isinstance(spaces, dict):
            for key, value in list(spaces.items()):
                if isinstance(value, list):
                    spaces[key] = [_remap(v, real, tree, env_root) for v in value]


def _leaks():
    """Modules of the repo's own packages that did not come from the clean copy, or from the real repo at all."""
    out = os.environ.get("SV_DEPS_LEAKS")
    real, tree = os.environ.get("SV_DEPS_REAL"), os.environ.get("SV_DEPS_TREE")
    if not out or not real or not tree:
        return
    real, tree = _real(real), _real(tree)
    env_root = os.environ.get("SV_DEPS_ENV")
    env_root = _real(env_root) if env_root else None
    own = {n for n in os.environ.get("SV_DEPS_OWN", "").split(",") if n}
    found = []
    for name, module in list(sys.modules.items()):
        where = getattr(module, "__file__", None)
        if not isinstance(where, str) or not where:
            continue
        probe = _real(where)
        outside = not _under(probe, tree)
        stray = _under(probe, real) and not _under(probe, tree) and not (env_root and _under(probe, env_root))
        if (name.partition(".")[0] in own and outside) or stray:
            found.append(name)
    if found:
        try:
            with open(out, "a", encoding="utf-8") as f:
                f.write("\n".join(sorted(set(found))[:20]) + "\n")
        except OSError:
            pass


def _start():
    with contextlib.suppress(Exception):  # never stop the run
        _fix()
        atexit.register(_leaks)


_start()
