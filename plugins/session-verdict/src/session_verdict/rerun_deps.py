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
import io
import os
import re
import shlex
import shutil
import stat
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from .gitrepo import GitError, git

_MAX_FILES = 3_000_000
_SKEW_NS = 2_000_000_000
_INSPECT_SECONDS = 30.0  # the whole look at the installed environment; past it the environment is refused
_MAX_METADATA_BYTES = 64 * 1024 * 1024  # a RECORD or METADATA above this size refuses the environment (not read)
_CACHES = (".cache", ".vite", ".vitest")  # written by test runs: each is an empty folder in the copy, never the original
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
    roots: tuple[str, ...] = ()  # folders of the copy that must come first on the path (see own_names)
    refused: str | None = None
    allowed: tuple[str, ...] = ()  # packages added during the session that a manifest or lockfile change explains
    shims: Path | None = None  # a folder of launchers for the venv's python runners only (see python_shims); never the venv bin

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
        text = f"re-run used your installed environment for dependencies ({self.label}); dependencies from your installed environment, not independent"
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


def own_names(tree: Path, deps: Deps | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The importable names of the repo's own code, as the clean copy holds it, and the folders (relative to the copy) that
    must come first on the path: every package root anywhere in the copy (a folder with `__init__.py` whose parent has none,
    which covers `libs/helper/helper` and namespace folders) and the `.py` modules at the top and in `src`. The folders are
    those whose package an installed copy in the environment would shadow."""
    skip = {"node_modules", "site-packages", "venv", "env", "build", "dist", "target"}
    sites = _sites(deps.root) if deps is not None and deps.root is not None else []
    installed = {p.name.removesuffix(".py") for site in sites for p in site.iterdir()} if sites else set()
    names: list[str] = []
    roots: list[str] = []
    for dirpath, dirnames, filenames in os.walk(tree):
        depth = len(Path(dirpath).relative_to(tree).parts)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in skip) if depth < 6 else []
        here = Path(dirpath)
        if "__init__.py" in filenames and not (here.parent / "__init__.py").is_file() and here != tree and here.name.isidentifier():
            names.append(here.name)
            if here.name in installed:
                roots.append(here.parent.relative_to(tree).as_posix())
        elif here == tree or here == tree / "src":
            names += [f[:-3] for f in filenames if f.endswith(".py") and f[:-3].isidentifier()]
    return tuple(dict.fromkeys(names))[:200], tuple(dict.fromkeys(roots))[:20]


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


_QUOTED = re.compile(r"""["']([^"']+)["']""")
_LEAD = re.compile(r"""^[\s"'/-]*(@?[A-Za-z0-9][A-Za-z0-9._/-]*)""")


def _strip_comment(line: str, json_file: bool) -> str:
    """The line without a `#` comment (a whole-line one, or one after whitespace); JSON has none."""
    if json_file:
        return line
    return re.sub(r"(^|\s)#.*$", "", line)


def _line_names(line: str, json_file: bool) -> set[str]:
    """The package names a manifest line can name: the first word of each quoted string (a requirement or a key), the key
    before `=` or `:`, and the first word of a bare line (a requirements.txt entry). A comment names nothing."""
    text = _strip_comment(line, json_file).strip()
    if not text or text.startswith("-"):
        return set()
    out = set()
    for quoted in _QUOTED.findall(text):
        out.add(quoted.rsplit("node_modules/", 1)[-1])
        got = _LEAD.match(quoted)
        if got:
            out.add(got.group(1))
    if not json_file or not _QUOTED.search(text):
        got = _LEAD.match(text.split("=")[0].split(":")[0] if "=" in text or ":" in text else text)
        if got:
            out.add(got.group(1).split("@")[0] or got.group(1))
            out.add(got.group(1))
    return {_norm(n.split("@")[0] if not n.startswith("@") else "@" + n[1:].split("@")[0]) for n in out if n}


def manifest_tokens(top: Path, base: str | None) -> tuple[set[str], tuple[str, ...]]:
    """The package names in the lines the work added to dependency manifests and lockfiles, since the base (else HEAD), and
    the files that changed; untracked manifests count whole. Comments name nothing."""
    specs = [f":(glob)**/{m}" for m in _MANIFESTS] + list(_MANIFESTS)
    names: set[str] = set()
    files: list[str] = []
    try:
        diff = git(top, "diff", "--no-ext-diff", "--no-color", "-U0", base or "HEAD", "--", *specs, check=False)
        current = ""
        for line in diff.splitlines():
            if line.startswith("+++ "):
                current = line[4:].removeprefix("b/")
                files.append(current)
            elif line.startswith("+"):
                names |= _line_names(line[1:], current.endswith(".json"))
        for path in git(top, "ls-files", "-z", "--others", "--exclude-standard", "--", *specs, check=False).split("\0"):
            if path and (top / path).is_file():
                files.append(path)
                for line in (top / path).read_text(encoding="utf-8", errors="replace").splitlines():
                    names |= _line_names(line, path.endswith(".json"))
    except (GitError, OSError):
        pass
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


class EnvError(Exception):
    """The installed environment cannot be inspected, so it is refused (the message says why, with no full path)."""


def _deadline() -> float:
    return time.monotonic() + _INSPECT_SECONDS


def _tick(deadline: float | None) -> None:
    """Raise when the look at the installed environment has run past its time bound."""
    if deadline is not None and time.monotonic() > deadline:
        raise EnvError(f"the look at it did not finish within {_INSPECT_SECONDS:.0f} seconds")


def _is_regular(path: str | Path) -> bool:
    """Whether path is a regular file, without opening it: a FIFO, device or link is never read."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _read_text(path: Path) -> str:
    """The text of a metadata file (RECORD, METADATA, direct_url.json), read only when it is a regular file and at most the
    size cap, as strict UTF-8. Raises OSError when it is missing, EnvError when it is not a regular file, too large, or not
    valid UTF-8: the environment is refused."""
    shown = f"{path.parent.name}/{path.name}"
    if not _is_regular(path):
        if not os.path.lexists(path):
            raise FileNotFoundError(shown)
        raise EnvError(f"{shown} is not a regular file")
    if os.path.getsize(path) > _MAX_METADATA_BYTES:
        raise EnvError(f"{shown} is larger than {_MAX_METADATA_BYTES} bytes")
    with open(path, "rb") as f:
        data = f.read(_MAX_METADATA_BYTES + 1)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise EnvError(f"{shown} is not valid UTF-8") from None


def _newer(root: Path, start_ns: int, deadline: float | None = None) -> list[str]:
    """Paths of the files under root (links not followed) whose modification or status-change time is after start_ns."""
    found, seen, stack = [], 0, [str(root)]
    while stack:
        _tick(deadline)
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


def _digest_matches(path: str, spec: str, deadline: float | None = None) -> bool:
    algo, _, want = spec.partition("=")
    if not _is_regular(path):
        return False
    try:
        h = hashlib.new(algo)
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                _tick(deadline)
                h.update(chunk)
    except (OSError, ValueError):
        return False
    return base64.urlsafe_b64encode(h.digest()).rstrip(b"=").decode() == want


def _py_facts(root: Path) -> tuple[bytes, str] | None:
    """The bytecode magic number and cache tag for the environment's Python, read from pyvenv.cfg and this checker's own
    Python (never by running the environment's interpreter: a planted `.pth` would run). None when the versions differ."""
    try:
        cfg = (root / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
        found = re.search(r"^version(?:_info)?\s*=\s*(\d+)\.(\d+)", cfg, re.MULTILINE)
        implementation = re.search(r"^implementation\s*=\s*(\S+)", cfg, re.MULTILINE)
    except OSError:
        return None
    if found is None or (int(found.group(1)), int(found.group(2))) != sys.version_info[:2] or \
            (implementation is not None and implementation.group(1).lower() != sys.implementation.name):
        return None
    import importlib.util
    return importlib.util.MAGIC_NUMBER, sys.implementation.cache_tag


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
    if not _is_regular(path):
        return False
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


def _installed(root: Path, top: Path, deadline: float | None = None
               ) -> tuple[dict[str, tuple[str, str]], dict[str, set[str]], set[str]]:
    """From the dist-info folders of the environment: each listed file's real path with its distribution and recorded hash,
    each distribution's requirements, and the distributions that are an editable install of this repo itself. Metadata is
    read only as regular files, as strict UTF-8; a file that cannot be read that way raises EnvError (a missing one is
    skipped, as before)."""
    files: dict[str, tuple[str, str]] = {}
    needs: dict[str, set[str]] = {}
    own: set[str] = set()
    for site in _sites(root):
        for info in site.glob("*.dist-info"):
            _tick(deadline)
            name = _norm(info.name.removesuffix(".dist-info").rsplit("-", 1)[0])
            files[os.path.realpath(info / "RECORD")] = (name, "")
            try:
                record = _read_text(info / "RECORD")
            except FileNotFoundError:
                continue
            except OSError:
                raise EnvError(f"{info.name}/RECORD could not be read") from None
            try:
                if "\0" in record:  # csv rejects NUL on some Pythons and realpath raises on it: refused the same way on all
                    raise EnvError(f"{info.name}/RECORD has a NUL byte in a path, so its files cannot be checked")
                for row in csv.reader(io.StringIO(record, newline="")):
                    _tick(deadline)
                    if row:
                        files[os.path.realpath(os.path.join(site, row[0]))] = (name, row[1] if len(row) > 1 else "")
            except csv.Error:
                raise EnvError(f"{info.name}/RECORD is not a readable CSV") from None
            try:
                meta = _read_text(info / "METADATA")
            except FileNotFoundError:
                continue
            except OSError:
                raise EnvError(f"{info.name}/METADATA could not be read") from None
            needs[name] = {_norm(m.group(1)) for m in re.finditer(r"^Requires-Dist:\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?![^\n]*extra\s*==)",
                                                                  meta, re.MULTILINE)}
            try:
                direct = _read_text(info / "direct_url.json")
            except FileNotFoundError:
                direct = ""
            except OSError:
                raise EnvError(f"{info.name}/direct_url.json could not be read") from None
            if '"editable": true' in direct.replace('":true', '": true') and (
                    "file://" in direct and os.path.realpath(top).replace(os.sep, "/").lstrip("/") in direct.replace("%20", " ")):
                own.add(name)
    return files, needs, own


_INFO_FILES = frozenset({"METADATA", "RECORD", "INSTALLER", "REQUESTED", "WHEEL", "direct_url.json", "top_level.txt"})
_PTH_LINE = re.compile(r"import (__editable___\w+_finder); \1\.install\(\)")


def _editable_file(path: str, top: Path) -> bool:
    """Whether a file an editable install of the repo wrote is only what pip writes for it: a file of its install record
    folder (not `entry_points.txt`, which can name a plugin), or an `__editable__*` `.pth` whose lines are folders of the
    repo (or the finder's install line), or the matching `__editable___*_finder.py` that holds the repo's folders and no
    call that starts a program."""
    name = os.path.basename(path)
    if os.path.dirname(path).endswith(".dist-info"):
        return name in _INFO_FILES
    if not _is_regular(path):
        return False
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    real = os.path.realpath(top).replace(os.sep, "/")
    if name.startswith("__editable__") and name.endswith(".pth"):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return bool(lines) and all(_PTH_LINE.fullmatch(line) or os.path.realpath(line).replace(os.sep, "/").startswith(real)
                                   for line in lines)
    if name.startswith("__editable___") and name.endswith("_finder.py"):
        bad = ("subprocess", "os.system", "exec(", "eval(", "__import__", "popen", "socket")
        return "MAPPING" in text and real in text.replace("\\\\", "/").replace("\\", "/") and not any(b in text for b in bad)
    return False


def fresh_check(files: Mapping[str, tuple[str, str]], name: str, start_ns: int) -> set[str]:
    """{name} when every file the install record lists for it (a `.pyc` aside) that exists is newer than the session start,
    as a fresh install leaves them; else empty. A row added to an old package's record leaves its other files old."""
    for path, (owner, _hash) in files.items():
        if owner != name or path.endswith(".pyc"):
            continue
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if max(st.st_mtime_ns, st.st_ctime_ns) <= start_ns:
            return set()
    return {name}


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
        manifest = base / "package.json"
        if not _is_regular(manifest):
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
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
    deadline = _deadline()
    try:
        if deps.root is not None:
            facts = _py_facts(deps.root)
            files, needs, mine = _installed(deps.root, deps.top, deadline)
            for path in _newer(deps.root, start_ns, deadline):
                real = os.path.realpath(path)
                base_name = os.path.basename(path)
                if path.endswith(".pyc") and _own_pyc(path, facts, start_ns):
                    continue
                if base_name in ("CACHEDIR.TAG", ".gitignore") and os.path.dirname(path) == str(deps.root):
                    continue
                owner = files.get(real)
                if owner is None:
                    loose.append(os.path.relpath(path, deps.root))
                elif owner[1] and not _digest_matches(real, owner[1], deadline):
                    loose.append(os.path.relpath(path, deps.root) + " (differs from the install record)")
                else:
                    touched.setdefault(owner[0], []).append(path)
            for n in sorted(mine & set(touched)):
                for path in touched[n]:
                    if not _editable_file(path, deps.top):
                        loose.append(f"{os.path.relpath(path, deps.root)} (an editable install of the repo may only write "
                                     "its own `__editable__` file and install record)")
            for n in sorted(touched):
                if n not in fresh_check(files, n, start_ns):
                    loose.append(f"{n} (its install record lists files older than the session: not a fresh install)")
                    touched.pop(n)
            ok = _closure({n for n in touched if n in names or n in mine}, needs) | mine
            loose += [f"{n} (not named by a manifest or lockfile change)" for n in sorted(touched) if n not in ok]
            py_names = sorted(n for n in touched if n in ok and n not in mine)
        else:
            py_names = []
        js_names: list[str] = []
        if deps.node is not None:
            link = repo_link(deps.node, deps.top, deadline)
            if link is not None:
                shown = os.path.relpath(link, deps.top).replace(os.sep, "/")
                return dataclasses.replace(deps, refused=f"{shown} links into the repo's own tree, so a package in node_modules "
                                           "can resolve back into the working tree: the installed node_modules is not used")
            found: dict[str, int] = {}
            for path in _newer(deps.node, start_ns, deadline):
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
    except (OverflowError, EnvError) as exc:
        return dataclasses.replace(deps, refused=f"the installed environment could not be checked ({exc})")
    if loose:
        shown = ", ".join(loose[:3]) + (f" and {len(loose) - 3} more" if len(loose) > 3 else "")
        return dataclasses.replace(deps, refused=f"the installed environment changed during the session with no matching "
                                                 f"change to a dependency manifest or lockfile ({shown})")
    return dataclasses.replace(deps, allowed=tuple(dict.fromkeys([*py_names, *js_names]))[:8])


_PY_RUNNERS = ("python", "python3", "pytest", "py.test")


def is_python_runner(argv: Sequence[str]) -> bool:
    """Whether a step starts a Python interpreter or pytest (by the program's name, Windows suffixes removed)."""
    if not argv:
        return False
    name = re.split(r"[\\/]", argv[0])[-1].lower().removesuffix(".exe")
    return name in _PY_RUNNERS or re.fullmatch(r"python\d+(\.\d+)?", name) is not None


def python_shims(run_root: Path, root: Path) -> Path | None:
    """A folder of launchers for the virtualenv's python runners and nothing else (allow-list): each launcher starts the
    venv's own program by its absolute path, so the interpreter finds its pyvenv.cfg, and the venv's other programs (a
    `node`, `npm`, `make`, `go` in `.venv/bin`) are never reachable by name. None when the venv has no interpreter, and on
    Windows: there the re-run refuses .cmd and .bat launchers, so a Windows step is rewritten to the venv's python.exe by
    windows_venv_argv instead."""
    nt = os.name == "nt"
    bindir = root / ("Scripts" if nt else "bin")
    if nt or not _program(root).exists():
        return None
    folder = run_root / "venv-shims"
    folder.mkdir(parents=True, exist_ok=True)
    for name in _PY_RUNNERS:
        program = bindir / (name + (".exe" if nt else ""))
        if not program.is_file():
            continue
        if nt:
            (folder / (name + ".cmd")).write_text(f'@"{program}" %*\r\n', encoding="utf-8")
        else:
            quoted = str(program).replace("'", "'\\''")
            launcher = folder / name
            launcher.write_text(f"#!/bin/sh\nexec '{quoted}' \"$@\"\n", encoding="utf-8")
            launcher.chmod(0o755)
    return folder


_NAMED_PYTHON = ("python", "python3", "pytest", "py.test")


def _program_name(word: str) -> str:
    return re.split(r"[\\/]", word)[-1].lower().removesuffix(".exe")


def windows_venv_argv(argv: tuple[str, ...], root: Path) -> tuple[tuple[str, ...], str | None]:
    """On Windows the virtualenv is never put on the PATH. A step that starts python, python3, pytest or py.test runs the
    venv's own python.exe by its absolute path (pytest as `python.exe -m pytest`), which needs no .cmd launcher. Any other
    step that needs the venv by name (a shell, or a word that names python or pytest) is not rewritten: the returned reason
    says it could not run there. Every other step is unchanged, so a fake Scripts\\node.exe or go.exe is never used."""
    if not argv:
        return argv, None
    if not is_python_runner(argv):
        shell = _program_name(argv[0]) in ("cmd", "sh", "bash", "powershell", "pwsh")
        named = any(_program_name(word) in _NAMED_PYTHON for word in argv[1:])
        if shell or named:
            return argv, ("needs the virtualenv's Python by name, which cannot be used on Windows (the venv is not on the PATH "
                          "there); a step that starts python or pytest directly runs")
        return argv, None
    python = str(root / "Scripts" / "python.exe")
    if _program_name(argv[0]) in ("pytest", "py.test"):
        return (python, "-m", "pytest", *argv[1:]), None
    return (python, *argv[1:]), None


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + os.sep)


def repo_link(node: Path, top: Path, deadline: float | None = None) -> str | None:
    """The first link under node_modules (top level or nested, following links into node_modules folders) that resolves into
    the repo's own tree outside node_modules, or None. Such a link (a workspace package) makes a require from anywhere in
    the installed tree walk up to the working tree, which the clean copy cannot show, so the installed tree is refused."""
    real_top, real_node = os.path.realpath(top), os.path.realpath(node)
    stack, seen = [node], set()
    while stack:
        _tick(deadline)
        folder = stack.pop()
        here = os.path.realpath(folder)
        if here in seen:
            continue
        seen.add(here)
        for dirpath, dirnames, filenames in os.walk(folder):
            _tick(deadline)
            for name in (*dirnames, *filenames):
                path = os.path.join(dirpath, name)
                if not os.path.islink(path):
                    continue
                there = os.path.realpath(path)
                if _inside(there, real_top) and not _inside(there, real_node):
                    return path
                if os.path.isdir(there) and _inside(there, real_node):
                    stack.append(there)
    return None


def node_state(node: Path) -> dict[str, tuple[int, int]]:
    """Each entry under the installed node_modules (links not followed) with its modification time and size, so a write the
    re-run makes into the developer's own tree is named after the run."""
    state: dict[str, tuple[int, int]] = {}
    for dirpath, dirnames, filenames in os.walk(node):
        for name in (*dirnames, *filenames):
            path = os.path.join(dirpath, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            state[os.path.relpath(path, node).replace(os.sep, "/")] = (st.st_mtime_ns, st.st_size)
    return state


def changed_in_node(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    """The entries added, removed or changed between two node_state looks, sorted."""
    return sorted(set(before) ^ set(after)) + sorted(k for k in set(before) & set(after) if before[k] != after[k])


def link_node_modules(deps: Deps, dest: Path) -> None:
    """Give the clean copy a node_modules made of links to the installed one. Nothing under the copy's node_modules may
    reach the real repo: a link into the repo (a workspace package, a `.bin` entry for it) is pointed at the copy, and a
    real folder that holds such a link is made of links itself (so a link inside it is pointed at the copy too). A test
    cache is an empty folder in the copy, so a test run writes into the run folder and never into the original. Nothing
    is linked when the copy has one, or a link cannot be made (the strict behaviour)."""
    node = deps.node
    target = dest / "node_modules"
    if node is None or os.path.lexists(target):
        return
    real_top = os.path.realpath(deps.top)
    real_node = os.path.realpath(node)

    def inside(path: str, root: str) -> bool:
        return path == root or path.startswith(root + os.sep)

    def reaches_repo(there: str) -> bool:
        return inside(there, real_top) and not inside(there, real_node)

    def escapes(folder: Path) -> bool:
        """Whether a link under folder (links not followed, only listed) reaches the repo outside node_modules."""
        for dirpath, dirnames, filenames in os.walk(folder):
            for name in (*dirnames, *filenames):
                path = os.path.join(dirpath, name)
                if os.path.islink(path) and reaches_repo(os.path.realpath(path)):
                    return True
        return False

    def make(src: Path, out: Path, depth: int) -> None:
        if depth > 16:
            raise OSError("node_modules is nested too deeply to link")
        if src.is_symlink():
            there = os.path.realpath(src)
            if reaches_repo(there):
                os.symlink(os.path.join(dest, os.path.relpath(there, real_top)), out)
            elif os.path.isdir(there) and escapes(Path(there)):
                folder(Path(there), out, depth + 1)
            else:
                os.symlink(str(src), out)
        elif src.is_dir() and escapes(src):
            folder(src, out, depth + 1)
        else:
            os.symlink(str(src), out)

    def folder(src: Path, out: Path, depth: int) -> None:
        out.mkdir()
        for child in sorted(src.iterdir()):
            make(child, out / child.name, depth)

    try:
        target.mkdir()
        for entry in sorted(node.iterdir()):
            if entry.name in _CACHES:
                (target / entry.name).mkdir()
            else:
                make(entry, target / entry.name, 0)
    except OSError:
        shutil.rmtree(target, ignore_errors=True)


def env_vars(deps: Deps, run_root: Path, hook: Path | None) -> dict[str, str]:
    """What the steps are given so that the hook can keep the repo's own code on the clean copy."""
    tree = run_root / "tree"
    out = {"SV_DEPS_REAL": str(deps.top), "SV_DEPS_TREE": str(tree), "SV_DEPS_LEAKS": str(run_root / "deps-leaks.txt"),
           "SV_DEPS_OWN": ",".join(deps.own), "SV_DEPS_ROOTS": os.pathsep.join(deps.roots)}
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

