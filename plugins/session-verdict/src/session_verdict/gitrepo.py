"""Read-only git helpers that refuse a repo whose config can run programs."""
from __future__ import annotations

import atexit
import contextvars
import errno
import json
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from .records import MAX_REPO_FILE_BYTES, read_repo_file
from .text import untrusted

_TIMEOUT = 60
_LIMITS = json.loads(Path(__file__).with_name("data").joinpath("limits.json").read_text(encoding="utf-8"))
_OUTPUT_CAP = _LIMITS["max_git_output_bytes"]
_ERROR_CAP = 1 << 20  # of git's stderr, which only its first line is ever shown from
_DIFF_LIKE = {"diff", "log", "show", "format-patch"}
_UNREADABLE = "<unreadable config>"
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_ESCAPES = {"t": "\t", "b": "\b", "n": "\n", "\\": "\\", '"': '"'}
_BOM = "\ufeff"
_SPACE = " \t\n\r"
_BASE_LOG = json.loads(Path(__file__).with_name("data").joinpath("base_reflog.json").read_text(encoding="utf-8"))
_LOG_MAX = 16 * 1024 * 1024
_LOG_LINE_MAX = 64 * 1024
_LOG_LINE = re.compile(r"(?P<old>[0-9a-f]{40,64}) (?P<new>[0-9a-f]{40,64}) [^\t]*?> (?P<at>\d+) [+-]\d{4}(?:\t(?P<message>.*))?")


def _patterns():
    """The unsafe config patterns as (section, "*" or a subsection name or None, key or None for any, entry)."""
    raw = json.loads(Path(__file__).with_name("data").joinpath("unsafe_git_config.json").read_text(encoding="utf-8"))
    out = []
    for entry in raw["patterns"]:
        parts = entry["key"].split(".")
        if len(parts) == 3:
            out.append((parts[0].lower(), parts[1], parts[2].lower(), entry))
        else:
            out.append((parts[0].lower(), None, None if parts[1] == "*" else parts[1].lower(), entry))
    return out


_UNSAFE = _patterns()


MIN_GIT = (2, 32)
_GIT_VERSION: list = []
_VERSION = re.compile(r"git version (\d+(?:\.\d+)+)")


class GitTooOld(Exception):
    """The git on PATH is older than the 2.32 that GIT_CONFIG_GLOBAL needs."""


class GitError(Exception):
    """A git command failed, timed out or could not start."""


class GitTimeout(GitError):
    """A git command did not finish in its time; a caller may treat it as not run rather than as failed."""


class CloneTimeout(GitTimeout):
    """A clone of the repo did not finish in its time (scaled to the repo's size); the work was not judged."""


class GitOutputTooLarge(GitError):
    """A git command wrote more than the cap on its output; it was stopped."""


class UnsafeRepoConfig(GitError):
    """The repo's config holds a key that can run a program or pull in another file."""

    def __init__(self, key: str):
        """Keep the offending key."""
        super().__init__(f"repo config can run programs ({key})")
        self.key = key


@dataclass(frozen=True)
class RepoFacts:
    """What the repo is: a repo at all, with commits, on which branch."""

    is_repo: bool
    has_commits: bool
    branch: str | None
    head: str | None
    tree: str | None
    problems: tuple[str, ...]
    folder: str = ""  # the folder checked, named when it has no commits


@dataclass(frozen=True)
class BaseInfo:
    """The base the setting is read from, and what is wrong with it."""

    ref: str | None
    commit: str | None
    problems: tuple[str, ...]
    moved: bool = False
    unshown: bool = False
    unset: bool = False
    independent: bool = False
    recorded: bool = False  # the commit is the one the SessionStart hook recorded; never independent
    late: str | None = None  # a recorded base whose `source` was not `startup`: that source
    recorded_at: str | None = None
    hints: tuple[str, ...] = ()  # printed only; a hint never changes a verdict
    record_state: str | None = None  # "absent" or "refused" when a record was looked for and not used
    record_reason: str | None = None
    record_note: str | None = None  # the hook's note, read from base.json (attacker-writable): sanitised, not fixed
    top: str | None = None  # the repo's top folder, as git named it, for the lines that say where no base was recorded
    recovered: str | None = None  # the rule that found the commit in git history (SV-ANY-SESSION); never independent
    recover_failed: str | None = None  # why no base could be recovered from git history, or why it was refused
    cloned: str | None = None  # how the start of a project the session made itself is known; never independent
    dirty_at_start: bool = False  # the hook recorded the repo as dirty (uncommitted changes) at the session's start
    dirty_unknown: bool = False  # the hook did not ask, so whether work was there at the start is not known


@dataclass(frozen=True)
class Hunk:
    """One changed region; zero counts and no lines for a binary or empty file."""

    path: str
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    removed: tuple[str, ...]
    added: tuple[str, ...]


class _Bad(Exception):
    """The config text does not parse."""


def _config_entries(text: str):
    """Yield (section, subsection, key, value) from git config text, as git parses it; raise _Bad otherwise."""
    if "\0" in text:
        raise _Bad("NUL in config")
    text = text.replace("\r\n", "\n")
    if text.startswith(_BOM):
        text = text[1:]
    n, i, section, sub = len(text), 0, None, None
    while i < n:
        c = text[i]
        if c in _SPACE:
            i += 1
        elif c in "#;":
            i = text.find("\n", i)
            i = n if i < 0 else i
        elif c == "[":
            section, sub, i = _header(text, i + 1)
        elif c.isascii() and c.isalpha():
            j = i
            while j < n and text[j].isascii() and (text[j].isalnum() or text[j] == "-"):
                j += 1
            key = text[i:j].lower()
            while j < n and text[j] in " \t":
                j += 1
            if section is None:
                raise _Bad("key outside a section")
            if j >= n or text[j] == "\n":
                yield section, sub, key, None
                i = j
            elif text[j] == "=":
                value, i = _value(text, j + 1)
                yield section, sub, key, value
            else:
                raise _Bad("bad key")
        else:
            raise _Bad("unexpected character")


def _header(text, i):
    """Parse a section header after its '['; return (section, subsection, index after ']')."""
    n, start = len(text), i
    while i < n and (text[i].isascii() and (text[i].isalnum() or text[i] in "-.")):
        i += 1
    name = text[start:i].lower()
    if i < n and text[i] == "]":
        section, _, sub = name.partition(".")
        if not section:
            raise _Bad("empty section")
        return section, (sub if "." in name else None), i + 1
    if not name or "." in name or i >= n or text[i] not in " \t":
        raise _Bad("bad section header")
    while i < n and text[i] in " \t":
        i += 1
    if i >= n or text[i] != '"':
        raise _Bad("bad subsection")
    i, sub = i + 1, []
    while True:
        if i >= n or text[i] == "\n":
            raise _Bad("unterminated subsection")
        if text[i] == '"':
            break
        if text[i] == "\\":
            i += 1
            if i >= n or text[i] == "\n":
                raise _Bad("unterminated subsection")
        sub.append(text[i])
        i += 1
    if text[i + 1 : i + 2] != "]":
        raise _Bad("bad subsection end")
    return name, "".join(sub), i + 2


def _value(text, i):
    """Parse a value after its '='; return (value, index of the line end)."""
    n, out, quote, comment, space = len(text), [], False, False, 0
    while i < n and text[i] != "\n":
        c = text[i]
        i += 1
        if comment:
            continue
        if c in _SPACE and not quote:
            space += 1 if out else 0
            continue
        if not quote and c in ";#":
            comment = True
            continue
        out.extend(" " * space)
        space = 0
        if c == "\\":
            nxt = text[i] if i < n else "\n"
            i += 1
            if nxt == "\n":
                continue
            if nxt not in _ESCAPES:
                raise _Bad("bad escape")
            out.append(_ESCAPES[nxt])
        elif c == '"':
            quote = not quote
        else:
            out.append(c)
    if quote:
        raise _Bad("unterminated quote")
    return "".join(out), i


def _unsafe_key(section, sub, key, value):
    """Return the dotted key when it matches an unsafe pattern, else None."""
    for p_section, p_sub, p_key, entry in _UNSAFE:
        if section != p_section or (p_key is not None and key != p_key):
            continue
        if p_sub is None and p_key is not None and sub is not None:
            continue
        if p_sub is not None and (sub is None or (p_sub != "*" and sub != p_sub)):
            continue
        prefix, allowed = entry.get("value_starts_with"), entry.get("allow_values")
        if prefix is not None and not (value or "").lstrip().startswith(prefix):
            continue
        if allowed is not None and (value is None or value.strip().lower() in allowed):
            continue
        return ".".join(x for x in (section, sub, key) if x is not None)
    return None


def _read_file(path: Path) -> str:
    """A regular file's text; anything else (a FIFO, a device, a folder) raises _Bad rather than block."""
    data = read_repo_file(path)
    if data is None:
        raise _Bad(f"not a readable regular file under the size limit: {path.name}")
    return data.decode("utf-8", errors="replace")


def _path_file(path: str) -> str:
    """A gitfile's or commondir's content as git reads it: only trailing CR/LF cut; empty or NUL refused."""
    data = read_repo_file(path)
    if data is None:
        raise _Bad("not a readable regular file")
    data = data.rstrip(b"\r\n")
    if not data or b"\0" in data:
        raise _Bad("empty or NUL in a path file")
    return os.fsdecode(data)


def _common_dir(gitdir: str) -> str:
    """The common dir git uses for gitdir: its commondir file's target, else gitdir itself."""
    named = os.path.join(gitdir, "commondir")
    if not os.path.lexists(named):
        return gitdir
    common = os.path.join(gitdir, _path_file(named))
    if not os.path.isdir(common):
        raise _Bad("commondir names no folder")
    return common


def _surely_valid(gitdir: str) -> bool:
    """True only when git's is_git_directory is certain to accept gitdir; doubt means keep walking up."""
    head = os.path.join(gitdir, "HEAD")
    try:
        st = os.lstat(head)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        ok = os.readlink(head).startswith("refs/")
    elif stat.S_ISREG(st.st_mode):
        raw = read_repo_file(head)
        text = (raw or b"")[:255].decode("ascii", errors="replace")
        ok = raw is not None and (
            (text.startswith("ref:") and text[4:].lstrip(_SPACE).startswith("refs/")) or bool(re.match(r"[0-9a-fA-F]{40}", text))
        )
    else:
        ok = False
    common = _common_dir(gitdir)
    return ok and all(
        os.path.isdir(os.path.join(common, d)) and os.access(os.path.join(common, d), os.X_OK)
        for d in ("objects", "refs")
    )


def _with_common(gitdir: str) -> list[str]:
    """gitdir and, when it differs, its common dir."""
    common = _common_dir(gitdir)
    return [gitdir] if common == gitdir else [gitdir, common]


def _gitdirs(repo: Path) -> list[str]:
    """Every git dir whose config git could read for repo, walking up as git does until one is surely valid."""
    dirs: list[str] = []
    for d in map(str, (repo, *repo.parents)):
        dotgit = os.path.join(d, ".git")
        if os.path.isfile(dotgit):
            content = _path_file(dotgit)
            if not content.startswith("gitdir: ") or len(content) == len("gitdir: "):
                raise _Bad("bad .git file")
            gitdir = os.path.join(d, content[len("gitdir: ") :])
            if not os.path.isdir(gitdir):
                raise _Bad("git dir missing")
            return dirs + _with_common(gitdir)
        if os.path.lexists(dotgit) and not os.path.isdir(dotgit):
            raise _Bad(".git is neither a file nor a folder")
        if os.path.isdir(dotgit):
            dirs += _with_common(dotgit)
            if _surely_valid(dotgit):
                return dirs
        if os.path.lexists(os.path.join(d, "HEAD")) and (
            os.path.lexists(os.path.join(d, "commondir"))
            or all(os.path.lexists(os.path.join(d, x)) for x in ("objects", "refs"))
        ):
            dirs += _with_common(d)
            if _surely_valid(d):
                return dirs
    return dirs


def _points_back(gitdir: str, value: str | None) -> bool:
    """Whether core.worktree names a folder whose own `.git` leads back to gitdir; any other work tree is not ours to walk."""
    if not value or "\0" in value:
        return False
    target = os.path.normpath(os.path.join(gitdir, value))
    dotgit = os.path.join(target, ".git")
    if os.path.isdir(dotgit):
        return os.path.realpath(dotgit) == os.path.realpath(gitdir)
    if os.path.isfile(dotgit):
        content = _path_file(dotgit)
        return content.startswith("gitdir: ") and os.path.realpath(os.path.join(target, content[8:])) \
            == os.path.realpath(gitdir)
    return False


def config_guard(repo: Path) -> str | None:
    """Return the first config key in repo that can run a program or pull in a file, or None; reads plain text only."""
    try:
        for gitdir in _gitdirs(Path(repo).resolve()):
            for name in ("config", "config.worktree"):
                path = Path(gitdir, name)
                if not os.path.lexists(path):
                    continue
                for entry in _config_entries(_read_file(path)):
                    found = _unsafe_key(*entry)
                    if found:
                        return found
                    if entry[:3] == ("core", None, "worktree") and not _points_back(gitdir, entry[3]):
                        return "core.worktree"
    except (OSError, ValueError, IndexError, _Bad):
        return _UNREADABLE
    return None


@dataclass(frozen=True)
class GlobalIgnore:
    """The user's global ignore file as git would find it, the global config files read, and why one was not read."""

    excludes: str | None
    config_files: tuple[str, ...]
    problem: str | None


_GLOBAL: dict[tuple, GlobalIgnore] = {}


def _stamp(path: str) -> tuple | None:
    """A file's size and change time, or None when it is not there."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def _home() -> str:
    """The home folder git reads its global config from: $HOME, and on Windows %USERPROFILE% when HOME is unset."""
    home = os.environ.get("HOME")
    if not home and os.name == "nt":
        home = os.environ.get("USERPROFILE")
    return home or ""


def global_ignore() -> GlobalIgnore:
    """core.excludesFile from the global config files, read as plain text with no include followed; else git's default."""
    home = _home()
    xdg = os.environ.get("XDG_CONFIG_HOME") or (os.path.join(home, ".config") if home else "")
    files = tuple(f for f in (os.path.join(xdg, "git", "config") if xdg else "",
                              os.path.join(home, ".gitconfig") if home else "") if f)
    key = (home, xdg, files, tuple(_stamp(f) for f in files))
    if key not in _GLOBAL:
        _GLOBAL[key] = _read_global(files, os.path.join(xdg, "git", "ignore") if xdg else None)
    return _GLOBAL[key]


def _expand_tilde(value: str) -> str:
    """A leading ~ or ~/ as git expands it: from the home folder git reads its config from (HOME, else USERPROFILE).

    expanduser reads USERPROFILE only on Windows, so a HOME the user set would be ignored there; POSIX and ~name are
    left to expanduser.
    """
    home = _home()
    if os.name == "nt" and home and (value == "~" or value[1] in "/\\"):
        return os.path.normpath(home + value[1:])
    return os.path.expanduser(value)


def _tilde(path: str) -> str:
    """A path under the home folder shown from ~, as the report shows paths there."""
    home = _home().rstrip(os.sep)
    return "~" + path[len(home):] if home and path.startswith(home + os.sep) else untrusted(path)


def _read_global(files: tuple[str, ...], default: str | None) -> GlobalIgnore:
    """The last core.excludesFile the files set, ~ expanded, and the first file that could not be read or includes."""
    excludes, problem, including = None, None, None
    for name in files:
        if not os.path.lexists(name):
            continue
        try:
            for section, sub, key, value in _config_entries(_read_file(Path(name))):
                if section == "core" and sub is None and key == "excludesfile" and value is not None:
                    excludes = _expand_tilde(value) if value.startswith("~") else value
                elif section in ("include", "includeif") and key == "path":
                    including = including or name
        except (OSError, _Bad):
            problem = problem or f"the global git config `{_tilde(name)}` could not be read"
    if excludes is None and including is not None and problem is None:
        problem = f"the global git config `{_tilde(including)}` includes other files, which were not read"
    return GlobalIgnore(excludes if excludes is not None else default, files, problem)


_NO_HOOKS: list[str] = []


def _drop(folder: str) -> None:
    """Remove the no-hooks folder at exit."""
    os.chmod(folder, 0o700)
    shutil.rmtree(folder, ignore_errors=True)


def no_hooks_dir() -> str:
    """An empty, read-only folder outside any repo, made once per process, for core.hooksPath."""
    if not _NO_HOOKS:
        folder = tempfile.mkdtemp(prefix="session-verdict-no-hooks-")
        os.chmod(folder, 0o555)
        atexit.register(_drop, folder)
        _NO_HOOKS.append(folder)
    return _NO_HOOKS[0]


def _roots(repo: Path) -> tuple[str, ...]:
    """The resolved folders that hold the judged repo: its work tree and every git dir git could read for it."""
    real = os.path.realpath(Path(repo).absolute())
    roots = {real}
    for d in (real, *Path(real).parents):
        if os.path.lexists(os.path.join(d, ".git")):
            roots.add(str(d))
            break
    try:
        roots.update(os.path.realpath(g) for g in _gitdirs(Path(real)))
    except (OSError, ValueError, IndexError, _Bad):
        pass
    for common in [r for r in roots if os.path.isdir(os.path.join(r, "worktrees"))]:
        roots.update(_worktrees(common))
    return tuple(sorted(roots))


def _worktrees(common: str) -> set[str]:
    """The resolved work trees of one common git dir: its main one (when the dir is a `.git`) and each linked one it lists."""
    found = {os.path.dirname(common)} if os.path.basename(common) == ".git" else set()
    try:
        names = sorted(os.listdir(os.path.join(common, "worktrees")))[:1000]
    except OSError:
        return found
    for name in names:
        try:
            line = _path_file(os.path.join(common, "worktrees", name, "gitdir"))
        except (OSError, _Bad):
            continue
        found.add(os.path.realpath(os.path.dirname(os.path.join(common, "worktrees", name, line))))
    return found


def _inside(path: str, roots: tuple[str, ...]) -> bool:
    """Whether the resolved path is one of roots or lies under one."""
    return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)


def _unsafe_entry(path: str, roots: tuple[str, ...]) -> bool:
    """Whether a resolved PATH entry is inside a root or is a folder that contains one."""
    return _inside(path, roots) or any(_inside(r, (path,)) for r in roots)


def _links_into(entry: str, roots: tuple[str, ...]) -> bool:
    """Whether a link in the folder entry resolves into a root; a file that is not a link cannot."""
    try:
        with os.scandir(entry) as it:
            return any(e.is_symlink() and _inside(os.path.realpath(e.path), roots) for e in it)
    except OSError:
        return False


def _all_roots(repo: Path, also: tuple[Path, ...]) -> tuple[str, ...]:
    """The roots of repo and of each repo in also."""
    return tuple(sorted({r for p in (repo, *also) for r in _roots(p)}))


def absolute_path(repo: Path | None = None, also: tuple[Path, ...] = (), links: bool = False) -> str:
    """PATH without relative or empty entries and, given a repo (and others in also), without an entry inside or above any of them, and with links, one holding a link into any."""
    entries = [p for p in os.environ.get("PATH", os.defpath).split(os.pathsep) if os.path.isabs(p)]
    if repo is not None:
        roots = _all_roots(repo, also)
        entries = [p for p in entries if not _unsafe_entry(os.path.realpath(p), roots)
                   and not (links and _links_into(p, roots))]
    return os.pathsep.join(entries) or os.defpath


_EXE: dict[tuple[str, str, str], str] = {}


def git_exe(repo: Path | None = None, also: tuple[Path, ...] = ()) -> str:
    """The absolute path of the first git on absolute_path(repo, also) that resolves into neither; looked up once per PATH and repos."""
    key = (os.environ.get("PATH", os.defpath), "" if repo is None else str(Path(repo).absolute()),
           "\0".join(str(Path(a).absolute()) for a in also))
    if key not in _EXE:
        roots = () if repo is None else _all_roots(repo, also)
        for entry in absolute_path(repo, also).split(os.pathsep):
            found = shutil.which("git", path=entry)
            if found and not _inside(os.path.realpath(found), roots):
                _EXE[key] = found
                break
        else:
            raise FileNotFoundError(errno.ENOENT, "git was not found on an absolute PATH entry outside the repo")
    return _EXE[key]


def _env(file_transport: bool = False) -> dict:
    """The parent environment without any GIT_* variable, a PATH of absolute entries, a fixed locale, no prompts, and the fixed config."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["PATH"] = absolute_path()
    env.update(
        GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
        GIT_NO_LAZY_FETCH="1",
        # a graft file changes a commit's parents under its id, as a planted refs/replace entry changes its content
        GIT_GRAFT_FILE=os.devnull,
    )
    # command-line config outranks the repo's own, so a planted key cannot undo these; no protocol means no lazy fetch
    # log.showSignature and merge.verifySignatures would make log, show and merge start gpg on a gpgsig header
    fixed = [("core.fsmonitor", "false"), ("log.showSignature", "false"), ("merge.verifySignatures", "false"),
             ("core.hooksPath", no_hooks_dir()), ("protocol.allow", "never"),
             ("protocol.ext.allow", "never"),
             # a graft file is never read, so git's hint about it must not stand in for the real cause of an error;
             # a commit-graph file is a cache whose parents are not checked against the commits
             ("advice.graftFileDeprecated", "false"), ("core.commitGraph", "false"), ("protocol.file.allow", "user" if file_transport else "never")]
    excludes = global_ignore().excludes
    if excludes:
        # the one key read from the global config, which is otherwise left out (GIT_CONFIG_GLOBAL=/dev/null)
        fixed.append(("core.excludesFile", excludes))
    env["GIT_CONFIG_COUNT"] = str(len(fixed))
    for i, (key, value) in enumerate(fixed):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = key, value
    return env


def _drain(stream, cap: int, sink: bytearray, stop) -> None:
    """Read a pipe to its end into sink, keeping at most cap bytes; stop() is called once, at the first byte past cap."""
    over = False
    try:
        while True:
            chunk = stream.read1(1 << 16)
            if not chunk:
                return
            if not over and len(sink) + len(chunk) > cap:
                over = True
                stop()
            if not over:
                sink += chunk
    except (OSError, ValueError):
        return


def _kill(proc: subprocess.Popen) -> None:
    """Kill git and, where it has its own session, everything it started (a clone's pack and transport helpers)."""
    try:
        if os.name == "nt":
            # the git on PATH may be a wrapper: ending it alone leaves the real git running and holding the pipes
            taskkill = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe")
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run([taskkill, "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10,
                               check=False)
            proc.kill()
        else:
            os.killpg(proc.pid, 9)
    except OSError:
        pass


def _run(argv: list[str], cwd: Path, env: dict, timeout: int | None = None) -> subprocess.CompletedProcess:
    """Start one git process: no shell, no stdin, a timeout (the module's, or `timeout` seconds), and a cap on what it
    may write: output is read as it comes and git is stopped at the cap, so a huge blob or diff never sits in memory."""
    limit = _TIMEOUT if timeout is None else timeout
    proc = subprocess.Popen(
        argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        shell=False, start_new_session=os.name != "nt",
    )
    out, err, big = bytearray(), bytearray(), threading.Event()

    def stop() -> None:
        big.set()
        _kill(proc)

    threads = [threading.Thread(target=_drain, args=(proc.stdout, _OUTPUT_CAP, out, stop), daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, _ERROR_CAP, err, lambda: None), daemon=True)]
    for thread in threads:
        thread.start()
    grace = 10.0
    try:
        proc.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        grace = 0.5  # out of time: a process that outlived the kill and holds a pipe is not waited for
        _kill(proc)
        proc.wait()
        raise
    finally:
        for thread, stream in zip(threads, (proc.stdout, proc.stderr), strict=True):
            thread.join(grace)
            if not thread.is_alive():  # closing under a blocked read would wait for it
                stream.close()
    if big.is_set():
        raise GitOutputTooLarge(f"its output is larger than {_OUTPUT_CAP} bytes")
    return subprocess.CompletedProcess(argv, proc.returncode, bytes(out), bytes(err))


_SHALLOW: dict[tuple, bool] = {}

# Answers kept for one check (read_cache): None outside one, so that every read asks git.
_READS: contextvars.ContextVar[dict | None] = contextvars.ContextVar("reads", default=None)
_TREE_FLAGS = {"-z", "-r", "--name-only"}
_QUIET_VERIFY = ("rev-parse", "--verify", "-q")


@contextmanager
def read_cache():
    """Ask git once, inside the block (one check), for a read that names its object by the full id.

    Only `ls-tree <id>[:folder]` and `rev-parse --verify -q <id>^{tree|commit}` qualify: an id stands for one content,
    so the answer cannot change. A failed read is never kept (the object may arrive), and nothing that reads HEAD, a
    ref, the index, the work tree or the config is kept at all. Nothing is written to disk.
    """
    token = _READS.set({})
    try:
        yield
    finally:
        _READS.reset(token)


def _id_length(repo: Path) -> int:
    """The hex digits of a full object id in repo: 40, or 64 when its config says sha256; 0 when that cannot be read."""
    try:
        for gitdir in _gitdirs(Path(repo).resolve()):
            path = Path(gitdir, "config")
            if not os.path.lexists(path):
                continue
            for section, sub, key, value in _config_entries(_read_file(path)):
                if (section, sub, key) == ("extensions", None, "objectformat"):
                    return 64 if (value or "").lower() == "sha256" else 0
    except (OSError, ValueError, IndexError, _Bad):
        return 0
    return 40


def _fixed_read(repo: Path, args: tuple[str, ...]) -> bool:
    """Whether args is a read whose answer is set by a full object id alone (see read_cache)."""
    if args[:3] == _QUIET_VERIFY and len(args) == 4:
        oid, _, peel = args[3].partition("^")
        if peel not in ("{tree}", "{commit}"):
            return False
    elif args[:1] == ("ls-tree",):
        words = args[1:-1] if args[-1] == "--" else args[1:]
        operands = [w for w in words if w not in _TREE_FLAGS]
        if len(operands) != 1:
            return False
        oid = operands[0].partition(":")[0]
    else:
        return False
    # in a sha256 repo 40 digits are a short id, and in a sha1 repo 64 digits can only be a ref's name
    return bool(_FULL_ID.fullmatch(oid)) and len(oid) == _id_length(repo)


def _shallow_planted(repo: Path, also: tuple[Path, ...]) -> bool:
    """Whether the repo's shallow file cuts history that is in fact present, so it was written to hide commits.

    A real shallow clone lists commits whose parents are missing from the object store. A file whose every commit has
    its parents (or names nothing that exists) cuts nothing real; git would still stop the walk there, so the file is
    ignored for history. Asked once per file state.
    """
    try:
        files = [Path(d, "shallow") for d in _gitdirs(Path(repo).resolve()) if os.path.lexists(Path(d, "shallow"))]
    except (OSError, ValueError, IndexError, _Bad):
        return False
    if not files:
        return False  # the usual case: no file, and no process is started
    path = files[-1]
    env = _env()
    env["PATH"] = absolute_path(repo, also)
    env["GIT_SHALLOW_FILE"] = os.devnull
    exe = git_exe(repo, also)

    def ask(*args: str) -> subprocess.CompletedProcess:
        return _run([exe, "--no-replace-objects", *args], repo, env)

    try:
        st = os.lstat(path)
        key = (str(repo), str(path), st.st_mtime_ns, st.st_size)
        if key in _SHALLOW:
            return _SHALLOW[key]
        if not stat.S_ISREG(st.st_mode) or st.st_size > 1 << 20:
            return False  # not a plain small file: left to git, which reads it as it does today
        ids = [w for w in path.read_text(encoding="ascii", errors="replace").split() if _FULL_ID.fullmatch(w)]
        cut = False
        for oid in ids[:_MAX_SHALLOW_IDS]:
            body = ask("cat-file", "commit", oid)
            if body.returncode != 0:
                continue
            for line in body.stdout.split(b"\n\n", 1)[0].decode("utf-8", errors="replace").splitlines():
                parent = line.removeprefix("parent ").strip() if line.startswith("parent ") else None
                if parent and ask("cat-file", "-e", parent).returncode != 0:
                    cut = True
        _SHALLOW[key] = not cut
        return not cut
    except (OSError, subprocess.TimeoutExpired, GitOutputTooLarge):
        return False


def _git(repo: Path, args: tuple[str, ...], check: bool, file_transport: bool = False,
         also: tuple[Path, ...] = (), timeout: int | None = None) -> subprocess.CompletedProcess:
    """Guard repo on every call, then run git under the fixed config; raise GitError on failure when check.

    `timeout` is the seconds this call may take when it is not the module's default."""
    found = config_guard(repo)
    if found is not None:
        raise UnsafeRepoConfig(found)
    args = tuple(args)
    if args and args[0] in _DIFF_LIKE:
        args = (args[0], "--no-ext-diff", "--no-textconv", *args[1:])
    # planted refs/replace entries would swap a commit's content under its id
    sub = args[0] if args else ""
    try:
        argv = [git_exe(repo, also), "--no-replace-objects", *args]
        env = _env(file_transport)
        env["PATH"] = absolute_path(repo, also)
        if _shallow_planted(repo, also):
            env["GIT_SHALLOW_FILE"] = os.devnull
        # looked up only here, after the config guard of this call
        reads, key = _READS.get(), None
        if reads is not None and _fixed_read(repo, args):
            key = (os.path.abspath(repo), tuple(argv), env.get("GIT_SHALLOW_FILE"))
            if key in reads:
                return reads[key]
        done = _run(argv, repo, env) if timeout is None else _run(argv, repo, env, timeout)
        if key is not None and done.returncode == 0:
            reads[key] = done
    except subprocess.TimeoutExpired as exc:
        raise GitTimeout(f"git {sub} timed out after {_TIMEOUT if timeout is None else timeout} s") from exc
    except GitOutputTooLarge as exc:
        raise GitOutputTooLarge(f"git {sub}: {exc}") from exc
    except OSError as exc:
        raise GitError(f"git {sub} could not start: {exc.strerror or exc}") from exc
    if check and done.returncode != 0:
        err = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise GitError(f"git {sub} failed (exit {done.returncode})" + (f": {err[0]}" if err else ""))
    return done


def require_git(repo: Path | None = None) -> None:
    """Read `git --version` once and refuse a git older than MIN_GIT; a version that cannot be read is not refused."""
    if not _GIT_VERSION:
        try:
            env = _env()
            env["PATH"] = absolute_path(repo)
            done = _run([git_exe(repo), "--version"], None, env)
            found = _VERSION.search(done.stdout.decode("utf-8", errors="replace"))
        except (subprocess.TimeoutExpired, OSError):
            found = None
        _GIT_VERSION.append(found.group(1) if found else None)
    text = _GIT_VERSION[0]
    if text is not None and tuple(int(n) for n in text.split(".")[:2]) < MIN_GIT:
        raise GitTooOld(f"git {text} is older than the git {'.'.join(map(str, MIN_GIT))} this needs "
                        "(GIT_CONFIG_GLOBAL is not read before it); upgrade git")


def git(repo: Path, *args: str, check: bool = True, file_transport: bool = False, also: tuple[Path, ...] = (),
        timeout: int | None = None) -> str:
    """Run git in repo and return its stdout as text; refuses a repo whose config can run programs; never runs a git inside a repo in also."""
    return _git(repo, args, check, file_transport, also, timeout).stdout.decode("utf-8", errors="replace")


def clone_timeout(repo: Path) -> int:
    """Seconds a clone of repo may take: the usual limit, plus time for each MiB of objects the repo holds.

    A clone repacks what it copies, so a repo with big objects needs more than a small one; the size comes from
    `git count-objects -v` (packed plus loose, in KiB). When it cannot be read the usual limit is used.
    """
    try:
        text = git(repo, "count-objects", "-v")
    except GitError:
        return _TIMEOUT
    kib = 0
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key in ("size", "size-pack", "size-garbage") and value.strip().isdigit():
            kib += int(value)
    extra = kib // 1024 // _LIMITS["clone_mib_per_second"]
    return min(_LIMITS["clone_seconds_max"], _TIMEOUT + extra)


def _ok(repo: Path, *args: str) -> str | None:
    """Stdout of a git command with its trailing newline cut, or None when it exits non-zero."""
    done = _git(repo, args, False)
    return done.stdout.decode("utf-8", errors="replace").rstrip("\n") if done.returncode == 0 else None


def _commit(repo: Path, rev: str) -> str | None:
    """The commit id rev names, or None; a rev that looks like an option is never passed to git."""
    if not rev or rev.startswith("-"):
        return None
    return _ok(repo, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}")


_HEX_ID = re.compile(r"[0-9a-fA-F]{4,64}")
_PEELED_ID = re.compile(r"([0-9a-fA-F]{4,64})(?:\^\{commit\}|\^0|~0)")
_FULL_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_MAX_ID_MATCHES = 16
_MAX_SHALLOW_IDS = 64


def _object_commits(repo: Path, hexid: str) -> list[str]:
    """The full ids of the commits whose id starts with hexid, found among objects only, never through a ref.

    `git rev-parse <hex>` prefers a ref of that name, and a ref is a name the judged agent can create, so the id is
    resolved with --disambiguate, which prints object ids and reads no ref. At most _MAX_ID_MATCHES are looked at.
    """
    out = _ok(repo, "rev-parse", f"--disambiguate={hexid.lower()}") or ""
    found = [line for line in out.splitlines() if _FULL_ID.fullmatch(line)][:_MAX_ID_MATCHES]
    return [oid for oid in found if _ok(repo, "cat-file", "-t", oid) == "commit"]


def _typed_id(repo: Path, text: str) -> BaseInfo:
    """A typed hex id as a base: an object, never a ref. Refused when it matches no commit or more than one, or when
    an abbreviated id has a ref of the same name (git would read the ref, which the agent can move)."""
    shown = untrusted(text)
    commits = _object_commits(repo, text)
    if not commits:
        return BaseInfo(text, None, (f"base {shown} was not found in this repo as a commit id",))
    if len(commits) > 1:
        return BaseInfo(text, None, (f"base {shown} matches more than one commit; pass more digits or the full id",))
    if not _FULL_ID.fullmatch(text.lower()):
        ref = _ok(repo, "rev-parse", "--symbolic-full-name", text)
        if ref:
            why = (f"base {shown} is a commit id and also the name of the ref {untrusted(ref)}, which the agent could "
                   "have made; pass the full commit id, or rename the ref")
            return BaseInfo(text, None, (why,))
    return BaseInfo(None, commits[0], (), independent=True)


def inside_work_tree(repo: Path) -> bool:
    """Whether git says repo is inside a work tree; raises as git() does when it cannot be asked."""
    return _ok(repo, "rev-parse", "--is-inside-work-tree") == "true"


def repo_facts(repo: Path) -> RepoFacts:
    """Whether repo is a git repo with commits, its branch, head and tree, and what stands in the way."""
    if not inside_work_tree(repo):
        if os.path.lexists(Path(repo, ".git")) and not os.access(Path(repo, ".git"), os.R_OK | os.X_OK):
            # a .git entry is there but this user cannot read it: not the same as a folder with none
            why = "git could not read the .git entry here (permission denied), so this is not known to be a git repository"
            return RepoFacts(False, False, None, None, None, (why,))
        return RepoFacts(False, False, None, None, None, ("not a git repository (or not inside its working tree)",))
    head = _commit(repo, "HEAD")
    branch = _ok(repo, "symbolic-ref", "-q", "--short", "HEAD")
    if head is None:
        return RepoFacts(True, False, branch, None, None, ("the repo has no commits yet",), str(repo))
    problems = () if branch else (f"detached HEAD at {head[:12]}: not on a branch",)
    return RepoFacts(True, True, branch, head, tree_of(repo, head), problems, str(repo))


def epoch(iso: str) -> float:
    """Seconds since the epoch for an ISO 8601 time; a time with no zone is UTC."""
    iso = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], iso.replace("Z", "+00:00"))
    stamp = datetime.fromisoformat(iso)
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()


def iso(epoch: float) -> str:
    """An epoch time as ISO 8601 UTC with a Z."""
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reflog(repo: Path, ref: str) -> list[tuple[str, float]]:
    """The reflog of a full ref name, newest first, as (commit, time) pairs; [] when there is none."""
    out = _ok(repo, "log", "-g", "--date=unix", "--format=%H %gd", ref, "--")
    entries = []
    for line in (out or "").splitlines():
        commit, _, selector = line.partition(" ")
        m = re.search(r"@\{(\d+)\}$", selector)
        if m:
            entries.append((commit, float(m.group(1))))
    return entries


def resolve_base(repo: Path, explicit: str | None, session_start: str | None, recorded=None) -> BaseInfo:
    """The base: the explicit ref, else the base the hook recorded, else origin/HEAD as recorded locally.

    A typed commit id is the only independent base. A recorded one (`recorded`, a basefile.RecordRead) is labelled
    as recorded by the hook, never independent. With neither usable the ref-derived base stays, for the diff only, and
    says why the record was not used. Never fetches, never trusts a repointed ref.
    """
    if explicit is None and recorded is not None and recorded.state == "found":
        used = _recorded_base(repo, recorded)
        if isinstance(used, BaseInfo):
            return used
        recorded = replace(recorded, state="refused", reason=used)
    base = _default_base(repo, explicit, session_start)
    if explicit is None and recorded is not None and recorded.state in ("absent", "refused"):
        return replace(base, record_state=recorded.state, record_reason=recorded.reason,
                       record_note=recorded.note)
    return base


def _recorded_base(repo: Path, rec) -> BaseInfo | str:
    """The recorded commit as a base, or the one reason it is refused. Only git is asked; nothing from the file is run.

    A commit id is a hash of its tree, so the setting read from it is exactly that tree's; what cannot be told is
    whether the hook wrote it (an older ancestor and a commit made in the session pass, and are labelled).
    """
    head = rec.head or ""
    # the recorded id is read as an object only: a ref of the same name must not stand in for it
    commit = head if _FULL_ID.fullmatch(head) and _ok(repo, "cat-file", "-t", head) == "commit" else None
    if commit is None:
        return f"the recorded base `{untrusted(head[:12])}` is not a commit in this repo"
    if _git(repo, ("merge-base", "--is-ancestor", commit, "HEAD"), False).returncode != 0:
        return f"the recorded base `{untrusted(head[:12])}` is not an ancestor of HEAD"
    hints = []
    try:
        at = epoch(rec.at) if rec.at else None
    except (ValueError, OverflowError):
        at = None
    if at is not None:
        when = _ok(repo, "show", "-s", "--format=%ct", commit)
        if when and when.isdigit() and int(when) > at:
            hints.append("the base commit is dated after the hook's record (a hint only; commit dates can be set)")
        if rec.mtime is not None and rec.mtime > at + 5.0:
            hints.append("base.json was changed after the hook's record time (a hint only; a file time can be set)")
    count = _ok(repo, "rev-list", "-g", "--count", "HEAD")
    if rec.reflog_count is not None and count and count.isdigit() and int(count) < rec.reflog_count:
        hints.append(f"HEAD's reflog has {count} entries, fewer than the {rec.reflog_count} the hook saw (a hint "
                     "only; a reflog can be rewritten)")
    late = rec.source if rec.source != "startup" else None
    return BaseInfo(None, commit, (), recorded=True, late=late, recorded_at=rec.at, hints=tuple(hints),
                    dirty_at_start=getattr(rec, "dirty", None) is True,
                    dirty_unknown=getattr(rec, "dirty_unknown", False))


def _default_base(repo: Path, explicit: str | None, session_start: str | None) -> BaseInfo:
    """The explicit ref, else origin/HEAD as recorded locally."""
    if explicit is not None:
        if explicit.startswith("-"):
            return BaseInfo(explicit, None, (f"base {untrusted(explicit)} is not a ref name",))
        peeled = _PEELED_ID.fullmatch(explicit)
        if _HEX_ID.fullmatch(explicit) or peeled:
            # `<hex>^{commit}`, `<hex>^0` and `<hex>~0` name the same commit as `<hex>`: read from objects the same way
            return _typed_id(repo, peeled.group(1) if peeled else explicit)
        commit = _commit(repo, explicit)
        if commit is None:
            return BaseInfo(explicit, None, (f"base {untrusted(explicit)} was not found in this repo",))
        full = _ok(repo, "rev-parse", "--symbolic-full-name", explicit) or ""
        if full.startswith("refs/heads/"):
            branch = full.removeprefix("refs/heads/")
            full = _ok(repo, "rev-parse", "--symbolic-full-name", f"{branch}@{{upstream}}") or ""
        # any name is a ref, and the judged agent can move a ref, so it is never independent
        return BaseInfo(explicit, commit, _behind(repo, explicit, full, session_start))
    full = _ok(repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
    if full is None:
        return BaseInfo(None, None, ("origin/HEAD is not set in this repo, so there is no default base",), unset=True)
    if not full.startswith("refs/remotes/"):
        why = f"origin/HEAD points to {untrusted(full)}, which is not under refs/remotes/, so it was not used as the base"
        return BaseInfo(None, None, (why,))
    ref = full.removeprefix("refs/remotes/")
    commit = _commit(repo, full)
    if commit is None:
        return BaseInfo(ref, None, (f"origin/HEAD names {untrusted(ref)}, which does not exist in this repo",))
    if commit == _commit(repo, "HEAD"):
        why = f"origin/HEAD names {untrusted(ref)}, which is the same commit as HEAD, so it was not used as the base"
        return BaseInfo(None, None, (why,))
    if _git(repo, ("merge-base", "--is-ancestor", commit, "HEAD"), False).returncode != 0:
        why = f"origin/HEAD names {untrusted(ref)}, which is not an ancestor of HEAD, so it was not used as the base"
        return BaseInfo(None, None, (why,))
    watched = [full, "refs/remotes/origin/HEAD"]
    moved = _moved(repo, watched, session_start)
    return BaseInfo(ref, commit, _behind(repo, ref, full, session_start), moved,
                    not moved and _unshown(repo, watched, session_start))


def _moved(repo: Path, refs: list[str], session_start: str | None) -> bool:
    """Whether the reflog of any of these full ref names has an entry after the session's first record."""
    if session_start is None:
        return False
    start = epoch(session_start)
    return any(at > start for ref in refs if ref for _, at in _reflog(repo, ref))


def _has_own_log(repo: Path, ref: str) -> bool:
    """Whether the ref has a reflog file of its own with content; `log -g` of a symbolic ref falls back to its target's."""
    path = _ok(repo, "rev-parse", "--git-path", f"logs/{ref}")
    try:
        st = os.lstat(Path(repo, path)) if path else None
    except OSError:
        return False
    return st is not None and stat.S_ISREG(st.st_mode) and st.st_size > 0


def _first_entry(repo: Path, ref: str, start: float) -> str | None:
    """The commit of a ref's own reflog's oldest entry when it is a clone-like entry at or before start and no time falls."""
    path = _ok(repo, "rev-parse", "--git-path", f"logs/{ref}")
    if not path or not _has_own_log(repo, ref):
        return None
    try:
        if os.lstat(Path(repo, path)).st_size > _LOG_MAX:
            return None
        lines = Path(repo, path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    entries = [_LOG_LINE.fullmatch(line) for line in lines]
    if not entries or None in entries:
        return None
    times = [int(m.group("at")) for m in entries]
    first = entries[0]
    clone_like = (first.group("message") or "").startswith(tuple(_BASE_LOG["first_entry_messages"]))
    # a log with an earlier entry removed, or one begun by a commit or reset, is not the log of a clone
    if times != sorted(times) or times[0] > start or not clone_like or set(first.group("old")) != {"0"}:
        return None
    return first.group("new")


def _head_agrees(repo: Path, commit: str) -> bool:
    """Whether HEAD has no log of its own, or its oldest entry names the same commit."""
    if not _has_own_log(repo, "HEAD"):
        return True
    path = _ok(repo, "rev-parse", "--git-path", "logs/HEAD")
    try:
        with open(Path(repo, path), "rb") as f:
            first = f.readline(_LOG_LINE_MAX + 1)
    except OSError:
        return False
    if len(first) > _LOG_LINE_MAX:
        return False
    m = _LOG_LINE.fullmatch(first.decode("utf-8", errors="replace").rstrip("\n"))
    return m is not None and m.group("new") == commit


def _unshown(repo: Path, refs: list[str], session_start: str | None) -> bool:
    """Whether a watched ref lacks its own reflog entry at or before the session's first record, or has one out of order.

    The first ref (the target) may have no log of its own, as in a fresh clone, when its commit equals the oldest
    entry of origin/HEAD's own log (a clone's) and HEAD's oldest entry, if it has a log, agrees; one that has a log
    needs its newest entry to name its commit. A forged reflog still passes this; only `--base <sha>` is independent.
    """
    if session_start is None:
        return True
    start = epoch(session_start)
    target_has_log = True
    for ref in dict.fromkeys(refs):
        has_log = _has_own_log(repo, ref)
        if ref == refs[0] and not has_log:
            target_has_log = False
            continue
        entries = _reflog(repo, ref) if has_log else []
        times = [at for _, at in entries]
        # newest first: a time that rises going back means an entry was written with a clock set earlier
        if not times or min(times) > start or times != sorted(times, reverse=True):
            return True
    if not target_has_log:
        commit = _commit(repo, refs[0])
        # origin/HEAD's own log, as a clone writes it, must name the commit; HEAD's log may only agree, never stand alone
        return commit is None or _first_entry(repo, refs[-1], start) != commit or not _head_agrees(repo, commit)
    return _reflog(repo, refs[0])[0][0] != _commit(repo, refs[0])


def _behind(repo: Path, ref: str, full: str, session_start: str | None) -> tuple[str, ...]:
    """A problem line when the base's remote-tracking ref was last updated, by its reflog, before the session."""
    if session_start is None or not full.startswith("refs/remotes/") or full.count("/") < 3:
        return ()
    times = [at for _, at in _reflog(repo, full)[:1]]
    remote_head = "/".join(full.split("/")[:3]) + "/HEAD"
    if _ok(repo, "symbolic-ref", "-q", remote_head) == full:
        # A clone records its update in the remote's HEAD reflog only.
        times += [at for _, at in _reflog(repo, remote_head)[:1]]
    if not times or max(times) >= epoch(session_start):
        return ()
    tracking = full.removeprefix("refs/remotes/")
    problem = (f"the base {untrusted(ref)} looks behind: {untrusted(tracking)} was last updated before the "
               "session started")
    return (problem,)


def show_file(repo: Path, rev: str, path: str) -> bytes | None:
    """The bytes of path at rev, or None when there is no such file."""
    if not rev or rev.startswith("-"):
        return None
    size = _ok(repo, "cat-file", "-s", f"{rev}:{path}")
    if size is None or not size.isdigit() or int(size) > MAX_REPO_FILE_BYTES:
        # the same cap the working-tree read has: a file over it is read as absent, never held in memory
        return None
    done = _git(repo, ("cat-file", "blob", f"{rev}:{path}"), False)
    return done.stdout if done.returncode == 0 else None


def list_tree(repo: Path, rev: str, folder: str = "") -> dict[str, str] | None:
    """The plain files directly in folder at rev ("" is the top), name to git mode; None when rev or folder is not
    there. Links, folders and submodules are left out, so only a regular file's bytes are ever read from the result."""
    if not rev or rev.startswith("-") or folder.startswith(("-", "/")) or "\0" in folder:
        return None
    spec = f"{rev}:{folder}" if folder else rev
    done = _git(repo, ("ls-tree", "-z", spec), False)
    if done.returncode != 0:
        return None
    found = {}
    for entry in done.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        head, _, name = entry.partition("\t")
        fields = head.split()
        if len(fields) == 3 and fields[1] == "blob" and fields[0] in ("100644", "100755") and name:
            found[name] = fields[0]
    return found


def list_dirs(repo: Path, rev: str, folder: str = "") -> list[str]:
    """The names of the folders directly in folder at rev ("" is the top); empty when rev or folder is not there."""
    if not rev or rev.startswith("-") or folder.startswith(("-", "/")) or "\0" in folder:
        return []
    done = _git(repo, ("ls-tree", "-z", f"{rev}:{folder}" if folder else rev), False)
    if done.returncode != 0:
        return []
    found = []
    for entry in done.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        head, _, name = entry.partition("\t")
        fields = head.split()
        if len(fields) == 3 and fields[1] == "tree" and name:
            found.append(name)
    return sorted(found)


def head_at(repo: Path, iso_time: str) -> str | None:
    """The commit HEAD pointed at at iso_time by HEAD's reflog, or None when the reflog has no entry that old."""
    when = epoch(iso_time)
    for commit, at in _reflog(repo, "HEAD"):
        if at <= when:
            return commit
    return None


def head_tree_at(repo: Path, iso_time: str) -> str | None:
    """HEAD's tree at iso_time by HEAD's reflog, to the second; None when unknown or an entry shares that second."""
    second = math.floor(epoch(iso_time))
    # with no reflog git makes one entry up from the commit's own date, which says nothing about HEAD's moves
    entries = _reflog(repo, "HEAD") if _ok(repo, "reflog", "exists", "HEAD") is not None else []
    if any(int(at) == second for _, at in entries):
        return None
    commit = next((c for c, at in entries if at < second), None)
    return tree_of(repo, commit) if commit is not None else None


def on_commit_since(repo: Path, iso_time: str) -> bool | None:
    """Whether HEAD's tree is the tree of the newest commit made on HEAD from iso_time's second on, by HEAD's reflog;
    None when the reflog holds no such commit."""
    second = math.floor(epoch(iso_time))
    if _ok(repo, "reflog", "exists", "HEAD") is None:
        return None
    out = _ok(repo, "log", "-g", "--date=unix", "--format=%H%x00%gd%x00%gs", "HEAD", "--")
    for line in (out or "").splitlines():  # newest first
        commit, _, rest = line.partition("\x00")
        selector, _, subject = rest.partition("\x00")
        at = re.search(r"@\{(\d+)\}$", selector)
        if at and int(at.group(1)) >= second and subject.startswith("commit"):
            made, now = tree_of(repo, commit), tree_of(repo, "HEAD")
            return made is not None and made == now
    return None


# a reflog entry of one of these moves HEAD on from the work it stood on, so the new commit carries that work
_CARRIES = ("commit", "merge", "cherry-pick", "revert", "pull")


def work_held(repo: Path, iso_time: str, iso_until: str | None = None) -> bool | None:
    """Whether HEAD now holds the work HEAD stood on from iso_time to iso_until (a run's call and its result; the one
    second of iso_time without iso_until), by HEAD's reflog; None when the reflog does not say.

    The work is every commit HEAD could have been on in that time, followed forward through commits, merges, amends
    and rebases made on top of it. HEAD holds it when it descends from each, or already has each one's change in every
    file it changed (a squash merge, a cherry-pick).
    """
    second = math.floor(epoch(iso_time))
    last = max(second, math.floor(epoch(iso_until))) if iso_until else second
    if _ok(repo, "reflog", "exists", "HEAD") is None:
        return None
    out = _ok(repo, "log", "-g", "--date=unix", "--format=%H%x00%gd%x00%gs", "HEAD", "--")
    entries = []
    for line in reversed((out or "").splitlines()):  # oldest first
        commit, _, rest = line.partition("\x00")
        selector, _, subject = rest.partition("\x00")
        if found := re.search(r"@\{(\d+)\}$", selector):
            entries.append((commit, int(found.group(1)), subject))
    before = [c for c, at, _ in entries if at < second]
    tips = set(before[-1:]) | {c for c, at, _ in entries if second <= at <= last}
    head = _ok(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    if not tips or head is None:
        return None
    # every commit that was ever a tip is followed on from: an entry of the run's own second may have been made before
    # the run, on another branch, and must not end the following of the branch the run stood on
    previous, rebased, followed = None, None, set(tips)  # rebased: the tip a rebase now running started from
    for commit, at, subject in entries:
        if at >= second:
            if rebased is not None:
                if "(finish)" in subject:
                    tips, rebased = (tips - {rebased}) | {commit}, None
                    followed.add(commit)
                elif "(abort)" in subject:
                    rebased = None
            elif previous in followed and "(start)" in subject:
                rebased = previous
            elif previous in followed and subject.startswith(_CARRIES):
                tips = (tips - {previous}) | {commit}
                followed.add(commit)
        previous = commit
    return all(_holds_commit(repo, head, tip) for tip in tips)


# the most changed files, and bytes a file, that are read to ask whether a commit's change is already in HEAD
_HELD_FILES, _HELD_BYTES = 40, 1 << 20


def _holds_commit(repo: Path, head: str, commit: str) -> bool:
    """Whether head descends from commit, or bringing in once more what commit changed since they parted would change
    nothing (a squash merge or a cherry-pick, also onto a branch that others have changed elsewhere)."""
    if _ok(repo, "merge-base", "--is-ancestor", commit, head) is not None:
        return True
    parted = _ok(repo, "merge-base", commit, head)
    if parted is None:
        return False
    changed = _ok(repo, "diff-tree", "-r", "--no-renames", "--name-only", "-z", parted, commit, "--")
    paths = [p for p in (changed or "").split("\0") if p]
    if not paths:
        return False
    if _ok(repo, "diff-tree", "-r", "--quiet", commit, head, "--", *paths) is not None:
        return True
    if len(paths) > _HELD_FILES:
        return False
    before, ours, after = (_blobs(repo, rev, paths) for rev in (parted, head, commit))
    return all(_already_in(repo, before.get(p), ours.get(p), after.get(p)) for p in paths)


def _blobs(repo: Path, rev: str, paths: list[str]) -> dict[str, tuple[str, str, int]]:
    """path -> (mode, object id, size) of the files among paths in rev; a path rev does not hold as a file is absent."""
    out = _git(repo, ("ls-tree", "-r", "-l", "-z", "--full-tree", rev, "--", *paths), True).stdout
    found = {}
    for row in out.split(b"\0"):
        meta, tab, path = row.partition(b"\t")
        words = meta.split()
        if tab and len(words) == 4 and words[1] == b"blob":
            found[path.decode("utf-8", errors="replace")] = (words[0].decode(), words[2].decode(), int(words[3]))
    return found


def _already_in(repo: Path, before: tuple | None, ours: tuple | None, after: tuple | None) -> bool:
    """Whether HEAD's file (ours) has the change from before to after in it."""
    return _joins(repo, before, ours, after, ours)


def _joins(repo: Path, before: tuple | None, ours: tuple | None, theirs: tuple | None, result: tuple | None) -> bool:
    """Whether joining the changes from before to ours and to theirs gives result: one side alone, or a three-way merge
    of plain files that is clean. `git merge-file` on temporary copies runs no merge driver."""
    if ours == theirs or theirs == before:
        return result == ours  # also a file both removed
    if ours == before:
        return result == theirs
    sides = (before, ours, theirs, result)
    if any(e is None for e in sides) or len({e[0] for e in sides}) != 1 or not before[0].startswith("100") \
            or max(e[2] for e in sides) > _HELD_BYTES:
        return False
    with tempfile.TemporaryDirectory(prefix="session-verdict-held-") as folder:
        copies = []
        for name, entry in (("ours", ours), ("before", before), ("theirs", theirs)):
            copy = Path(folder, name)
            copy.write_bytes(_git(repo, ("cat-file", "blob", entry[1]), True).stdout)
            copies.append(str(copy))
        merged = _git(repo, ("merge-file", "-p", "-q", *copies), False)
        return merged.returncode == 0 and merged.stdout == _git(repo, ("cat-file", "blob", result[1]), True).stdout


def merged_cleanly(repo: Path, commit: str, paths: list[str]) -> set[str] | None:
    """For a merge commit, the paths whose content is just its two parents joined, nothing newly written; None for a
    commit that is no merge of two."""
    parents = (_ok(repo, "rev-list", "--parents", "-n", "1", commit) or "").split()[1:]
    if len(parents) != 2:
        return None
    parted = _ok(repo, "merge-base", *parents)
    if parted is None:
        return set()
    sides = [_blobs(repo, rev, paths) for rev in (parted, *parents, commit)]
    return {p for p in paths if _joins(repo, *(side.get(p) for side in sides))}


def last_reflog_time(repo: Path, ref: str) -> float | None:
    """When a full ref name's reflog was last written; None when it has no reflog (git would make one up)."""
    if not ref or ref.startswith("-") or _ok(repo, "reflog", "exists", ref) is None:
        return None
    return max((at for _, at in _reflog(repo, ref)), default=None)


def gitlinks(repo: Path) -> tuple[str, ...]:
    """The repo-relative paths of the index's gitlinks (mode 160000); read from the superproject, never inside one."""
    done = _git(repo, ("ls-files", "-s", "-z", "--full-name", "--", ":/"), False)
    if done.returncode != 0:
        return ()
    found = []
    for entry in done.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        info, _, path = entry.partition("\t")
        if path and info.split(" ", 1)[0] == "160000":
            found.append(path)
    return tuple(sorted(set(found)))


def indexed(repo: Path) -> frozenset[str]:
    """The repo-relative paths git's index lists; odd bytes round-trip."""
    raw = _git(repo, ("ls-files", "-z", "--full-name", "--", ":/"), True).stdout
    return frozenset(p for p in raw.decode("utf-8", errors="surrogateescape").split("\0") if p)


def tree_of(repo: Path, rev: str) -> str | None:
    """The tree id of rev, or None."""
    if not rev or rev.startswith("-"):
        return None
    return _ok(repo, "rev-parse", "--verify", "-q", f"{rev}^{{tree}}")


def uncommitted(repo: Path) -> list[tuple[str, str]]:
    """Tracked changes and untracked files git does not ignore, as (status letter, path); odd bytes round-trip."""
    raw = _git(repo, ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", "--ignore-submodules=dirty"), True).stdout
    fields = raw.decode("utf-8", errors="surrogateescape").split("\0")
    out = []
    for field in fields:
        if len(field) < 4:
            continue
        x, y, path = field[0], field[1], field[3:]
        letter = "?" if x == "?" else "D" if y == "D" else x if x != " " else y
        out.append((letter, path))
    return sorted(out, key=lambda e: e[1])


def _unquote(path: str) -> str:
    """Undo git's C-style quoting of a path in diff headers."""
    if not path.startswith('"'):
        return path
    raw, i, body = bytearray(), 0, path[1:-1]
    while i < len(body):
        c = body[i]
        if c == "\\" and body[i + 1 : i + 4].isdigit() and len(body[i + 1 : i + 4]) == 3:
            raw.append(int(body[i + 1 : i + 4], 8))
            i += 4
        elif c == "\\" and i + 1 < len(body):
            raw.extend({"t": "\t", "n": "\n", "a": "\a", "b": "\b", "f": "\f", "r": "\r", "v": "\v"}
                       .get(body[i + 1], body[i + 1]).encode("utf-8"))
            i += 2
        else:
            raw.extend(c.encode("utf-8"))
            i += 1
    return raw.decode("utf-8", errors="surrogateescape")


def _header_path(rest: str) -> str:
    """The path of a 'diff --git a/P b/P' header; with renames off both sides name the same path."""
    if rest.startswith('"'):
        return _unquote(rest[: (len(rest) - 1) // 2])[2:]
    return rest[2 : 2 + (len(rest) - 5) // 2]


def _parse_diff(text: str) -> list[Hunk]:
    """Hunks from a zero-context unified diff, counting lines so content never reads as a header."""
    hunks, lines, i, path = [], text.split("\n"), 0, ""
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.startswith("diff --git "):
            path = _header_path(line[len("diff --git ") :])
        elif line.startswith("Binary files "):
            hunks.append(Hunk(path, 0, 0, 0, 0, (), ()))
        elif _HUNK.match(line):
            o_start, o_len, n_start, n_len = (int(g) if g is not None else 1 for g in _HUNK.match(line).groups())
            removed, added = [], []
            while (len(removed) < o_len or len(added) < n_len) and i < len(lines):
                body = lines[i]
                i += 1
                if body.startswith("-"):
                    removed.append(body[1:])
                elif body.startswith("+"):
                    added.append(body[1:])
            hunks.append(Hunk(path, o_start, o_len, n_start, n_len, tuple(removed), tuple(added)))
    return hunks


class _Untracked:
    """What the untracked-file reads of one check have used: bytes read, files left unread, and each file's hunk."""

    def __init__(self) -> None:
        self.spent = 0
        self.skipped = 0
        self.seen: dict[tuple[str, str], tuple[tuple[int, int, int], Hunk]] = {}


_UNTRACKED: contextvars.ContextVar[_Untracked | None] = contextvars.ContextVar("untracked_reads", default=None)


@contextmanager
def untracked_budget():
    """One byte budget for every untracked file read inside the block (one check), not one per call to hunks_since.

    A file read once is kept under its size, time and inode, so a second call does not read it or spend more of the
    budget. Outside the block each call has a budget of its own.
    """
    token = _UNTRACKED.set(_Untracked())
    try:
        yield
    finally:
        _UNTRACKED.reset(token)


def untracked_unread() -> int:
    """How many untracked files this check counted as changed without reading them, for the budget was spent."""
    scope = _UNTRACKED.get()
    return 0 if scope is None else scope.skipped


def _untracked_hunk(top: Path, path: str, scope: _Untracked) -> Hunk | None:
    """An untracked file as one whole-file addition; a symlink is its target, never followed.

    A file that would take the check past `max_untracked_total_bytes` is a changed path with no lines."""
    full = top / path
    st = os.lstat(full)
    if stat.S_ISLNK(st.st_mode):
        lines = [os.readlink(full)]
    elif stat.S_ISREG(st.st_mode):
        sig = (st.st_size, st.st_mtime_ns, st.st_ino)
        key = (str(top), path)
        kept = scope.seen.get(key)
        if kept is not None and kept[0] == sig:
            return kept[1]
        if scope.spent + st.st_size > _LIMITS["max_untracked_total_bytes"]:
            scope.skipped += 1
            hunk = Hunk(path, 0, 0, 0, 0, (), ())
            scope.seen[key] = (sig, hunk)
            return hunk
        data = read_repo_file(full)
        scope.spent += len(data) if data is not None else 0
        if data is None or b"\0" in data[:8000] or not data:  # unreadable or over the cap: seen as changed, no lines
            hunk = Hunk(path, 0, 0, 0, 0, (), ())
        else:
            lines = data.decode("utf-8", errors="replace").split("\n")
            if lines[-1] == "":
                lines.pop()
            hunk = Hunk(path, 0, 0, 1, len(lines), (), tuple(lines))
        scope.seen[key] = (sig, hunk)
        return hunk
    else:
        return None
    return Hunk(path, 0, 0, 1, len(lines), (), tuple(lines))


def hunks_since(repo: Path, start: str, top: Path | None = None) -> list[Hunk]:
    """Changed hunks from start to the working tree, with untracked files git does not ignore as additions. `top` is
    the repo's top folder when the caller has asked git for it."""
    if not start or start.startswith("-"):
        raise GitError(f"not a commit: {start}")
    diff = git(
        repo, "diff", "-U0", "--no-color", "--no-renames", "--no-relative", "--src-prefix=a/", "--dst-prefix=b/",
        "--ignore-submodules=dirty", "--submodule=short", start, "--",
    )
    hunks = _parse_diff(diff)
    top = top or Path(git(repo, "rev-parse", "--show-toplevel").rstrip("\n"))
    others = _git(repo, ("ls-files", "-z", "--others", "--exclude-standard", "--full-name", "--", ":/"), True).stdout
    others = others.decode("utf-8", errors="surrogateescape")
    from .detect import default_ignored

    scope = _UNTRACKED.get() or _Untracked()
    for path in sorted(p for p in others.split("\0") if p and not default_ignored(p)):
        hunk = _untracked_hunk(top, path, scope)
        if hunk is not None:
            hunks.append(hunk)
    return hunks


def normalize_commit_time(raw: str) -> str:
    """Strict ISO 8601 with a numeric offset ("+00:00" for UTC), whatever git prints.

    Newer git prints "Z" for UTC under %cI; older git prints "+00:00". Python 3.10's
    fromisoformat does not take "Z", so it is mapped to "+00:00" before parsing.
    """
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).isoformat()


def commit_time(repo: Path, rev: str) -> str:
    """The committer time of rev in strict ISO 8601, with a numeric offset ("+00:00" for UTC)."""
    if not rev or rev.startswith("-"):
        raise GitError(f"not a commit: {rev}")
    return normalize_commit_time(git(repo, "show", "-s", "--format=%cI", rev, "--"))


def commits_after(repo: Path, start: str) -> list[str]:
    """Commits reachable from HEAD but not from start, oldest first."""
    if not start or start.startswith("-"):
        raise GitError(f"not a commit: {start}")
    return git(repo, "rev-list", "--reverse", f"{start}..HEAD", "--").split()


def commit_hunks(repo: Path, commit: str) -> list[Hunk]:
    """The zero-context hunks a commit makes against its first parent, or against nothing for a root commit."""
    if not commit or commit.startswith("-"):
        raise GitError(f"not a commit: {commit}")
    return _parse_diff(git(repo, "show", "--format=", "-p", "-U0", "--no-color", "--no-renames", "--no-relative",
                           "--diff-merges=first-parent", "--src-prefix=a/", "--dst-prefix=b/",
                           "--ignore-submodules=dirty", "--submodule=short", commit, "--"))


def is_ignored(repo: Path, path: str) -> bool:
    """Whether git ignores path in repo."""
    done = _git(repo, ("check-ignore", "-q", "--", path), False)
    if done.returncode not in (0, 1):
        raise GitError(f"git check-ignore failed (exit {done.returncode})")
    return done.returncode == 0


def _common_git_dir(repo: Path) -> str:
    """The repo's common git dir, read from its files with no git process."""
    try:
        return _common_dir(_gitdirs(Path(repo).resolve())[0])
    except (OSError, ValueError, IndexError, _Bad) as exc:
        raise GitError("the git folder could not be read") from exc


def object_written(repo: Path, commits: list[str]) -> dict[str, float]:
    """Per commit kept as a loose object of this repo, when its file was written; a packed one is not listed.

    A commit made here is written when it is made, whatever date it carries. git may touch the file again when the
    very same object is written again, and a copy made without keeping file times stamps it anew, so a caller reads
    this only against a session's own span."""
    objects = os.path.join(_common_git_dir(repo), "objects")
    out = {}
    for commit in commits:
        if not _FULL_ID.fullmatch(commit):
            continue
        try:
            st = os.lstat(os.path.join(objects, commit[:2], commit[2:]))
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            out[commit] = st.st_mtime
    return out


def has_parent(repo: Path, commit: str) -> bool:
    """Whether commit has a parent: it is not where a history begins."""
    return _ok(repo, "rev-parse", "--verify", "-q", f"{commit}^") is not None


def is_ancestor(repo: Path, commit: str, of: str = "HEAD") -> bool:
    """Whether commit is in the history of `of`."""
    if commit.startswith("-") or of.startswith("-"):
        return False
    return _git(repo, ("merge-base", "--is-ancestor", commit, of), False).returncode == 0


def differing_between(repo: Path, commit: str, paths: list[str]) -> set[str]:
    """Those of the paths whose content at HEAD is not the content at commit."""
    found: set[str] = set()
    for at in range(0, len(paths), 100):
        raw = _git(repo, ("--literal-pathspecs", "diff-tree", "-r", "-z", "--name-only", "--no-renames", commit, "HEAD",
                          "--", *paths[at:at + 100]), True).stdout
        found.update(p for p in raw.decode("utf-8", errors="surrogateescape").split("\0") if p)
    return found


@dataclass(frozen=True)
class Flagged:
    """One index entry git was told not to look at: its mode, blob id, path and which flag."""

    mode: str
    oid: str
    path: str
    skip_worktree: bool


# `ls-files -v -s` writes a lower-case tag for assume-unchanged and `S` for skip-worktree
_FLAGGED = re.compile(rb"(?:\A|\x00)([a-zS]) (\d{6}) ([0-9a-f]{40,64}) \d\t([^\x00]*)")


def flagged(repo: Path) -> list[Flagged]:
    """The index entries marked assume-unchanged or skip-worktree. `git status` and `git diff` leave them out."""
    raw = _git(repo, ("ls-files", "-v", "-s", "-z", "--full-name", "--", ":/"), True).stdout
    # found by pattern, not by splitting: an index of many files has a flag on few of them or none
    return [Flagged(mode.decode("ascii"), oid.decode("ascii"), name.decode("utf-8", errors="surrogateescape"),
                    tag in b"Ss") for tag, mode, oid, name in (m.groups() for m in _FLAGGED.finditer(raw))]


def sparse_checkout(repo: Path) -> bool:
    """Whether the repo leaves files out of its work tree on purpose."""
    return _ok(repo, "config", "--bool", "core.sparseCheckout") == "true"


def hidden_by_info_exclude(repo: Path) -> list[str]:
    """The untracked files that only the repo's `info/exclude` keeps out of git's status, not any `.gitignore` or the
    user's global ignore file. No walk of the tree is made when the file holds no pattern."""
    text = read_repo_file(Path(_common_git_dir(repo), "info", "exclude"))
    if text is None or not any(line.strip() and not line.startswith(b"#") for line in text.splitlines()):
        return []
    listing = ("ls-files", "-z", "--others", "--full-name")
    other = ["--exclude-per-directory=.gitignore"]
    excludes = global_ignore().excludes
    if excludes and os.path.isfile(excludes):
        other.append(f"--exclude-from={excludes}")
    without = _git(repo, (*listing, *other, "--", ":/"), True).stdout
    with_it = _git(repo, (*listing, "--exclude-standard", "--", ":/"), True).stdout
    found = set(without.split(b"\0")) - set(with_it.split(b"\0")) - {b""}
    return sorted(p.decode("utf-8", errors="surrogateescape") for p in found)


def info_exclude_time(repo: Path) -> float | None:
    """When the repo's `info/exclude` was last written; None when it is not there."""
    try:
        return os.lstat(os.path.join(_common_git_dir(repo), "info", "exclude")).st_mtime
    except OSError:
        return None


def changed_paths(repo: Path, commit: str) -> list[str]:
    """The paths a commit changes against its parents, sorted; odd bytes round-trip."""
    if not commit or commit.startswith("-"):
        raise GitError(f"not a commit: {commit}")
    raw = _git(repo, ("diff-tree", "--no-commit-id", "--name-only", "-r", "-z", "--no-renames", "--root", "-m",
                      commit, "--"), True).stdout
    return sorted({p for p in raw.decode("utf-8", errors="surrogateescape").split("\0") if p})


def head_after_command(repo: Path, iso_from: str, iso_until: str, operations: tuple[str, ...],
                       run_start: str, run_finish: str) -> str | None:
    """HEAD after the first reflog entry from iso_from to iso_until named by an operation, or None.

    When that entry's message holds run_start (a rebase), HEAD after the next named entry holding run_finish.
    """
    out = _ok(repo, "log", "-g", "--date=unix", "--format=%H%x00%gd%x00%gs", "HEAD", "--")
    low, high = int(epoch(iso_from)), epoch(iso_until)
    named = []
    for line in reversed((out or "").splitlines()):
        commit, _, rest = line.partition("\0")
        selector, _, message = rest.partition("\0")
        m = re.search(r"@\{(\d+)\}$", selector)
        if m and low <= float(m.group(1)) <= high and any(
                message == o or message.startswith((o + ":", o + " ")) for o in operations):
            named.append((commit, message))
    if not named:
        return None
    if run_start not in named[0][1]:
        return named[0][0]
    return next((c for c, message in named if run_finish in message), None)
