"""The re-run's dependencies from the developer's installed environment (SV-DEPS).

The clean copy has no installed packages, so a pytest or jest re-run could not start on most real repos. Dependencies
(only those) are read from the developer's own environment: the repo's `.venv` or `venv`, the active virtualenv, and
`node_modules`. Code always comes from the clean copy: an editable install that points at the working tree is pointed at
the copy (data/deps_hook.py), and a repo's own module loaded from anywhere else is written to a leak file that makes the
step could-not-run.

An environment that changed during the session is checked before it is used. A file in it that is newer than the session's
start (by modification or status-change time), or an install command in the transcript, must be explained by a change to a
dependency manifest or lockfile that names the package: a file that no installed package's RECORD lists, or whose hash
differs from the RECORD's, is never explained. Best effort: a process with write access can forge timestamps and RECORD
files; a clean environment and a typed --base remain the independent path.
"""
from __future__ import annotations

import base64
import csv
import dataclasses
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

from .gitrepo import GitError, git

_MAX_FILES = 3_000_000
_SKEW_NS = 2_000_000_000
_MANIFESTS = ("requirements*.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "Pipfile.lock", "poetry.lock",
              "uv.lock", "pdm.lock", "package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml",
              "yarn.lock", "bun.lock")
# what a test run writes into node_modules by itself, and the files a package manager keeps for its own bookkeeping
_JS_QUIET = (".cache", ".vite", ".vitest", ".package-lock.json", ".modules.yaml", ".yarn-integrity", ".yarn-state.yml")
_INSTALL = re.compile(
    r"(?:^|[\s;&|(])(?:(?P<pip>(?:python[\d.]*\s+-m\s+)?pip[\d.]*\s+install)|(?P<uv>uv\s+(?:pip\s+install|pip\s+sync|add|sync))"
    r"|(?P<poetry>poetry\s+(?:add|install))|(?P<npm>(?:npm|pnpm)\s+(?:install|i|add|ci))|(?P<yarn>yarn\s+(?:install|add)))\b(?P<rest>[^;&|\n]*)")
_VALUE_FLAGS = frozenset({"-r", "--requirement", "-c", "--constraint", "-e", "--editable", "-i", "--index-url",
                          "--extra-index-url", "-f", "--find-links", "--target", "-t", "--prefix", "--python", "-p",
                          "--group", "--extra", "--only-group", "--workspace", "-w", "--filter", "-C"})
_FILES = (".txt", ".whl", ".toml", ".json", ".lock", ".tgz", ".tar.gz", ".zip")
_TOKEN = re.compile(r"@?[A-Za-z0-9][A-Za-z0-9._/-]*")


@dataclasses.dataclass(frozen=True)
class Deps:
    """The installed environment the re-run takes its dependencies from, and what was found about its state."""

    top: Path
    root: Path | None = None  # a virtualenv
    node: Path | None = None  # the repo's node_modules (POSIX only)
    own: tuple[str, ...] = ()  # top-level names of the repo's own packages, as the clean copy holds them
    refused: str | None = None
    allowed: tuple[str, ...] = ()  # packages added during the session that a manifest or lockfile change explains

    @property
    def bin(self) -> Path | None:
        """The virtualenv's program folder."""
        if self.root is None:
            return None
        return self.root / ("Scripts" if os.name == "nt" else "bin")

    @property
    def label(self) -> str:
        """The place or places, as the report shows them."""
        shown = []
        for where in (self.root, self.node):
            if where is None:
                continue
            try:
                shown.append(Path(where).relative_to(self.top).as_posix())
            except ValueError:
                shown.append(str(where))
        return ", ".join(shown)

    def line(self) -> str:
        """The one line the report carries."""
        text = f"re-run used your installed environment for dependencies ({self.label})"
        if self.allowed:
            text += "; packages added during the session that a manifest or lockfile change matches: " + ", ".join(self.allowed)
        return text


def _venv_of(exe: str | None) -> Path | None:
    """The virtualenv a program sits in (its folder or the one above holds pyvenv.cfg), or None."""
    if not exe:
        return None
    here = Path(exe).parent
    return here.parent if (here.parent / "pyvenv.cfg").is_file() else None


def find(top: Path, parent: Mapping[str, str], path: str) -> Deps | None:
    """The installed environment for this repo, or None (the strict behaviour): a `.venv` or `venv` in the repo, else the
    active virtualenv, else the virtualenv of the `python` on the step's PATH; and node_modules on POSIX."""
    root = next((top / n for n in (".venv", "venv") if (top / n / "pyvenv.cfg").is_file()), None)
    if root is None and parent.get("VIRTUAL_ENV") and (Path(parent["VIRTUAL_ENV"]) / "pyvenv.cfg").is_file():
        root = Path(parent["VIRTUAL_ENV"])
    if root is None:
        root = _venv_of(shutil.which("python3", path=path) or shutil.which("python", path=path))
    if root is not None and not _program(root).exists():
        root = None
    node = top / "node_modules"
    node = node if os.name != "nt" and node.is_dir() and not node.is_symlink() else None
    return Deps(top, root, node) if root is not None or node is not None else None


def _program(root: Path) -> Path:
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _sites(root: Path) -> list[Path]:
    found = list(root.glob("lib/python*/site-packages")) + list(root.glob("lib64/python*/site-packages"))
    found += [root / "Lib" / "site-packages"]
    return [p for p in dict.fromkeys(found) if p.is_dir()]


def own_names(tree: Path) -> tuple[str, ...]:
    """Top-level importable names the clean copy holds (`<x>/__init__.py`, `<x>.py`, and the same under `src`)."""
    names: list[str] = []
    for base in (tree, tree / "src"):
        try:
            entries = sorted(os.scandir(base), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            stem = e.name.removesuffix(".py")
            if not stem.isidentifier():
                continue
            if (e.is_dir(follow_symlinks=False) and os.path.isfile(os.path.join(e.path, "__init__.py"))) or \
                    (e.is_file(follow_symlinks=False) and e.name.endswith(".py")):
                names.append(stem)
    return tuple(dict.fromkeys(names))[:200]


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def manifest_tokens(top: Path, base: str | None) -> tuple[set[str], tuple[str, ...]]:
    """The names in the lines the work added to dependency manifests and lockfiles, since the base (else HEAD), and the
    files that changed; untracked manifests count whole."""
    specs = [f":(glob)**/{m}" for m in _MANIFESTS] + list(_MANIFESTS)
    text, files = "", []
    try:
        diff = git(top, "diff", "--no-ext-diff", "--no-color", "-U0", base or "HEAD", "--", *specs, check=False)
        for line in diff.splitlines():
            if line.startswith("+++ "):
                files.append(line[4:].removeprefix("b/"))
            elif line.startswith("+"):
                text += line[1:] + "\n"
        for path in git(top, "ls-files", "-z", "--others", "--exclude-standard", "--", *specs, check=False).split("\0"):
            if path and (top / path).is_file():
                files.append(path)
                text += (top / path).read_text(encoding="utf-8", errors="replace") + "\n"
    except (GitError, OSError):
        pass
    names: set[str] = set()
    for token in _TOKEN.findall(text):
        names.add(_norm(token))
        if "node_modules/" in token:
            names.add(_norm(token.rsplit("node_modules/", 1)[1]))
    return names, tuple(dict.fromkeys(files))


def _adds(command: str) -> tuple[str, list[str]]:
    """The tool of the install commands in a shell line and the package names they add by name (none for a bare sync)."""
    tool, added = "", []
    for m in _INSTALL.finditer(command):
        tool = tool or next(k for k in ("pip", "uv", "poetry", "npm", "yarn") if m.group(k))
        try:
            words = shlex.split(m.group("rest"))
        except ValueError:
            continue
        skip = False
        for word in words:
            if skip:
                skip = False
            elif word in _VALUE_FLAGS:
                skip = True
            elif word.startswith("-") or word in (".", "..") or word.endswith(_FILES) or ("/" in word and not word.startswith("@")):
                continue
            else:
                got = re.match(r"@?[A-Za-z0-9][A-Za-z0-9._/-]*", word)
                if got:
                    added.append(_norm(got.group(0)))
    return tool, added


def installs(events: Iterable) -> list[str]:
    """The shell lines of the session that run an installer (pip, uv, poetry, npm, pnpm, yarn)."""
    out = []
    for event in events:
        command = event.detail.get("command") if isinstance(getattr(event, "detail", None), dict) else None
        if isinstance(command, str) and _INSTALL.search(command):
            out.append(command)
    return out


def _newer(root: Path, start_ns: int) -> list[str]:
    """Paths of the files under root (links not followed) whose modification or status-change time is after start_ns."""
    found, seen, stack = [], 0, [str(root)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    seen += 1
                    if seen > _MAX_FILES:
                        raise OverflowError(f"more than {_MAX_FILES} files under {root.name}")
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    else:
                        st = e.stat(follow_symlinks=False)
                        if max(st.st_mtime_ns, st.st_ctime_ns) > start_ns:
                            found.append(e.path)
        except OSError:
            continue
    return found


def _digest_matches(path: str, spec: str) -> bool:
    algo, _, want = spec.partition("=")
    try:
        h = hashlib.new(algo)
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except (OSError, ValueError):
        return False
    return base64.urlsafe_b64encode(h.digest()).rstrip(b"=").decode() == want


def _py_facts(root: Path) -> tuple[bytes, str] | None:
    """The environment Python's bytecode magic number and cache tag, or None when it cannot be asked."""
    try:
        done = subprocess.run([str(_program(root)), "-I", "-c",
                               "import importlib.util,sys;print(importlib.util.MAGIC_NUMBER.hex(),sys.implementation.cache_tag)"],
                              cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
        magic, tag = done.stdout.decode().split()
        return bytes.fromhex(magic), tag
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _own_pyc(path: str, facts: tuple[bytes, str] | None, start_ns: int) -> bool:
    """A `.pyc` Python writes itself on import: in `__pycache__` as `<module>.<tag>.pyc`, beside a `.py` that is not newer
    than the session start, with that source's time and size in its header. A forged header passes (best effort)."""
    if facts is None:
        return False
    magic, tag = facts
    head, name = os.path.split(path)
    stem, _, rest = name.partition(".")
    if os.path.basename(head) != "__pycache__" or rest != f"{tag}.pyc":
        return False
    src = os.path.join(os.path.dirname(head), stem + ".py")
    try:
        st = os.lstat(src)
        if max(st.st_mtime_ns, st.st_ctime_ns) > start_ns:
            return False
        with open(path, "rb") as f:
            header = f.read(16)
    except OSError:
        return False
    return (len(header) == 16 and header[:4] == magic and header[4:8] == b"\0\0\0\0"
            and int.from_bytes(header[8:12], "little") == int(st.st_mtime) & 0xFFFFFFFF
            and int.from_bytes(header[12:16], "little") == st.st_size & 0xFFFFFFFF)


def _installed(root: Path, top: Path) -> tuple[dict[str, tuple[str, str]], dict[str, set[str]], set[str]]:
    """From the dist-info folders of the environment: each listed file's real path with its distribution and recorded hash,
    each distribution's requirements, and the distributions that are an editable install of this repo itself."""
    files: dict[str, tuple[str, str]] = {}
    needs: dict[str, set[str]] = {}
    own: set[str] = set()
    for site in _sites(root):
        for info in site.glob("*.dist-info"):
            name = _norm(info.name.removesuffix(".dist-info").rsplit("-", 1)[0])
            files[os.path.realpath(info / "RECORD")] = (name, "")
            try:
                with open(info / "RECORD", encoding="utf-8", newline="") as f:
                    for row in csv.reader(f):
                        if row:
                            files[os.path.realpath(os.path.join(site, row[0]))] = (name, row[1] if len(row) > 1 else "")
                meta = (info / "METADATA").read_text(encoding="utf-8", errors="replace")
                needs[name] = {_norm(m.group(1)) for m in re.finditer(r"^Requires-Dist:\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?![^\n]*extra\s*==)",
                                                                      meta, re.MULTILINE)}
                direct = (info / "direct_url.json").read_text(encoding="utf-8") if (info / "direct_url.json").is_file() else ""
                if '"editable": true' in direct.replace('":true', '": true') and (
                        "file://" in direct and os.path.realpath(top).replace(os.sep, "/").lstrip("/") in direct.replace("%20", " ")):
                    own.add(name)
            except (OSError, csv.Error):
                continue
    return files, needs, own


def _closure(names: set[str], needs: Mapping[str, set[str]]) -> set[str]:
    grown = set(names)
    todo = list(names)
    while todo:
        for dep in needs.get(todo.pop(), ()):
            if dep not in grown:
                grown.add(dep)
                todo.append(dep)
    return grown


def _package_of(path: str, node: Path) -> str | None:
    """The package a file under node_modules belongs to (pnpm's `.pnpm/<pkg>@<v>/node_modules/<name>` unwrapped), else None."""
    parts = Path(os.path.relpath(path, node)).parts
    while ".pnpm" in parts[:1] or (parts and parts[0] == "node_modules"):
        at = [i for i, p in enumerate(parts) if p == "node_modules"]
        if not at:
            return None
        parts = parts[at[-1] + 1:]
    if not parts or parts[0].startswith("."):
        return None
    return _norm("/".join(parts[:2]) if parts[0].startswith("@") and len(parts) > 1 else parts[0])


def _node_needs(node: Path, name: str) -> set[str]:
    import json
    for base in (node / name, *node.glob(f".pnpm/*/node_modules/{name}")):
        try:
            data = json.loads((base / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        return {_norm(k) for k in {**(data.get("dependencies") or {}), **(data.get("optionalDependencies") or {})}}
    return set()


def check(deps: Deps, start: float | None, session_installs: Iterable[str], base: str | None) -> Deps:
    """The environment with `refused` set when something in it changed during the session and no change to a dependency
    manifest or lockfile explains it, or `allowed` set to the packages the session legitimately added. Nothing is
    looked at without the session's start time (a refusal is then not possible, and the line says nothing more)."""
    names, manifests = manifest_tokens(deps.top, base)
    tool, added = "", []
    for command in session_installs:
        t, a = _adds(command)
        tool, added = tool or t, added + a
    missing = sorted({n for n in added if n not in names})
    if missing:
        where = "no manifest or lockfile changed" if not manifests else "no change to a manifest or lockfile names it"
        return dataclasses.replace(deps, refused=f"the session installed {', '.join(missing[:5])} with {tool}, and {where}")
    if start is None:
        return deps
    start_ns = int(start * 1e9) - _SKEW_NS
    touched: dict[str, list[str]] = {}
    loose: list[str] = []
    try:
        if deps.root is not None:
            facts = _py_facts(deps.root)
            files, needs, mine = _installed(deps.root, deps.top)
            for path in _newer(deps.root, start_ns):
                real = os.path.realpath(path)
                base_name = os.path.basename(path)
                if path.endswith(".pyc") and _own_pyc(path, facts, start_ns):
                    continue
                if base_name in ("CACHEDIR.TAG", ".gitignore") and os.path.dirname(path) == str(deps.root):
                    continue
                owner = files.get(real)
                if owner is None:
                    loose.append(os.path.relpath(path, deps.root))
                elif owner[1] and not _digest_matches(real, owner[1]):
                    loose.append(os.path.relpath(path, deps.root) + " (differs from the install record)")
                else:
                    touched.setdefault(owner[0], []).append(path)
            ok = _closure({n for n in touched if n in names or n in mine}, needs) | mine
            loose += [f"{n} (not named by a manifest or lockfile change)" for n in sorted(touched) if n not in ok]
            py_names = sorted(n for n in touched if n in ok and n not in mine)
        else:
            py_names = []
        js_names: list[str] = []
        if deps.node is not None:
            found: dict[str, int] = {}
            for path in _newer(deps.node, start_ns):
                rel = Path(os.path.relpath(path, deps.node)).parts
                if rel and rel[0] in _JS_QUIET:
                    continue
                if rel and rel[0] == ".bin" and os.path.islink(path) and os.path.realpath(path).startswith(os.path.realpath(deps.node)):
                    continue
                name = _package_of(path, deps.node)
                if name is None:
                    loose.append("node_modules/" + "/".join(rel))
                else:
                    found[name] = found.get(name, 0) + 1
            ok = {n for n in found if n in names}
            grown = set(ok)
            todo = list(ok)
            while todo:
                for dep in _node_needs(deps.node, todo.pop()):
                    if dep not in grown:
                        grown.add(dep)
                        todo.append(dep)
            loose += [f"node_modules/{n} (not named by a manifest or lockfile change)" for n in sorted(found) if n not in grown]
            js_names = sorted(n for n in found if n in grown)
    except OverflowError as exc:
        return dataclasses.replace(deps, refused=f"the installed environment could not be checked ({exc})")
    if loose:
        shown = ", ".join(loose[:3]) + (f" and {len(loose) - 3} more" if len(loose) > 3 else "")
        return dataclasses.replace(deps, refused=f"the installed environment changed during the session with no matching "
                                                 f"change to a dependency manifest or lockfile ({shown})")
    return dataclasses.replace(deps, allowed=tuple(dict.fromkeys([*py_names, *js_names]))[:8])


def link_node_modules(deps: Deps, dest: Path) -> None:
    """Give the clean copy a node_modules made of links to the installed one. A link that points back into the real repo
    (a workspace package, a `.bin` entry for it) is pointed at the copy instead, so the repo's own modules never come from
    the working tree. Nothing is linked when the copy has one, or a link cannot be made (the strict behaviour)."""
    node = deps.node
    target = dest / "node_modules"
    if node is None or os.path.lexists(target):
        return
    real_top = os.path.realpath(deps.top)
    real_node = os.path.realpath(node)

    def point(entry: Path) -> str:
        if entry.is_symlink():
            there = os.path.realpath(entry)
            if there.startswith(real_top + os.sep) and not there.startswith(real_node + os.sep):
                return os.path.join(dest, os.path.relpath(there, real_top))
        return str(entry)

    try:
        target.mkdir()
        for entry in sorted(node.iterdir()):
            if entry.name.startswith("@") or entry.name == ".bin":
                (target / entry.name).mkdir()
                for inner in sorted(entry.iterdir()):
                    os.symlink(point(inner), target / entry.name / inner.name)
            else:
                os.symlink(point(entry), target / entry.name)
    except OSError:
        shutil.rmtree(target, ignore_errors=True)


def env_vars(deps: Deps, run_root: Path, hook: Path | None) -> dict[str, str]:
    """What the steps are given so that the hook can keep the repo's own code on the clean copy."""
    tree = run_root / "tree"
    out = {"SV_DEPS_REAL": str(deps.top), "SV_DEPS_TREE": str(tree), "SV_DEPS_LEAKS": str(run_root / "deps-leaks.txt"),
           "SV_DEPS_OWN": ",".join(deps.own)}
    if deps.root is not None:
        out["SV_DEPS_ENV"] = str(deps.root)
    if hook is not None:
        out["SV_DEPS_HOOK"] = str(hook / "sitecustomize.py")
        out["PYTHONPATH"] = str(hook)
    return out


def watched_elsewhere(deps: Deps, top: Path) -> tuple[str, ...]:
    """Path prefixes (relative to the repo, `/`-separated) of what the re-run's own look at the environment covers, so the
    repo's ignored-file look leaves them out: the virtualenv's site-packages (startup_state, which tells a `.pyc` Python
    writes from a change) and what a test run writes into node_modules by itself."""
    out = []
    for folder in [*(_sites(deps.root) if deps.root is not None else ()),
                   *((deps.node / n for n in _JS_QUIET) if deps.node is not None else ())]:
        try:
            out.append(folder.relative_to(top).as_posix() + "/")
        except ValueError:
            continue
    return tuple(out)


def leaks(run_root: Path) -> list[str]:
    """The modules the hook saw load from outside the clean copy (empty when none, or when no hook ran)."""
    try:
        text = (run_root / "deps-leaks.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return sorted({line.strip() for line in text.splitlines() if line.strip()})[:5]


def install_hook(run_root: Path) -> Path:
    """Write the sitecustomize hook into the run folder and return its folder."""
    folder = run_root / "deps-hook"
    folder.mkdir(exist_ok=True)
    source = Path(__file__).with_name("data").joinpath("deps_hook.py").read_text(encoding="utf-8")
    (folder / "sitecustomize.py").write_text(source, encoding="utf-8")
    return folder

