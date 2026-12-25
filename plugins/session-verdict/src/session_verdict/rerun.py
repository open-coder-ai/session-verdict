"""The re-run: configured steps run in a throwaway copy of the working tree, with no shell and a minimal env."""
from __future__ import annotations

import ctypes
import dataclasses
import hashlib
import json
import os
import re
import select
import shutil
import signal as signals
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import fsops, rerun_deps, rerun_env, stream
from .detect import _DATA as _DETECT
from .detect import WORDS, default_ignored
from .gitrepo import (
    CloneTimeout,
    GitError,
    GitTimeout,
    UnsafeRepoConfig,
    absolute_path,
    clone_timeout,
    git,
    repo_facts,
    uncommitted,
)
from .model import RerunResult
from .records import read_repo_file
from .setting import RESERVED as SETUP
from .setting import Setting, Step
from .shell import runner_words
from .testfiles import has_tests
from .testout import collection_cause, junit_counts, junit_results, pytest_totals, silent, summarize

_KEEP = 32000
_RESULTS_CAP = 1 << 25
# An installed plugin could rewrite outcomes, so a pytest step first runs with plugin autoload off: that run gives the
# per-test results the asks read. A suite that does not pass that way runs once more with autoload as the user has it,
# and that run decides pass or fail.
# pytest's exit codes for an interrupted run, an internal error and a usage error: what a missing plugin gives
NEEDS_PLUGIN = ("pytest could not start when run again (a usage or internal error); it may need a plugin that is "
                "missing")
PLUGIN_RUN = ("the tests pass only with pytest plugins found on this computer, so no per-test result is shown")
_NO_PLUGIN_CODES = frozenset({2, 3, 4})
_NO_AUTOLOAD = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
_IGNORED_SKIP = _DETECT["ignored_hint_skip"]
_MAX_STEPS = 20
_MAX_SECONDS = 7200
_TOOLCHAIN = ("the build tools were missing in the separate test setup; this is not a test failure")
_NO_HOOKS = "session-verdict-no-hooks"
_KILL_GRACE = 10
_OVERLAY_CAP = 1 << 30
_SWEEP_ROUNDS = 5
_PR_SET_CHILD_SUBREAPER, _PR_GET_CHILD_SUBREAPER = 36, 37
_NT = os.name == "nt"
if _NT:
    from . import winfs
# the names of what a step sees on Windows, as data
_ENV = json.loads(Path(__file__).with_name("data").joinpath("rerun_env.json").read_text(encoding="utf-8"))
_SHIM = ("{program} is a {suffix} file, which this check does not run. Set the `python`, `node` or `.exe` form "
         "of the command in your settings file")


@dataclass(frozen=True)
class CopyInfo:
    """What the copy holds: the head commit, the uncommitted paths laid over it, and links pointing out of it."""

    head: str
    uncommitted: tuple[str, ...]
    outside_links: tuple[str, ...]
    ignored: tuple[str, ...] = ()  # names (never contents) of up to 5 gitignored files or folders the copy lacks
    deps: str = ""  # the one line saying the re-run took its dependencies from the installed environment (rerun_deps)


@dataclass(frozen=True)
class RawRun:
    """How one step ended; timeout is the step's limit in seconds."""

    exit_code: int | None
    signal: int | None
    timed_out: bool
    output: str
    timeout: int | None = None
    error: str | None = None
    ran: tuple[str, ...] = ()
    record: stream.Facts | None = None  # the runner's live record (launch.py), when it gave one


class RepoChanged(GitError):
    """The real repo is not as it was before the re-run (HEAD, a branch or tag, the index, git's config, a hook or an
    uncommitted file); a GitError, so the check ends as Can't tell with the message."""


_DEPS: rerun_deps.Deps | None = None  # the installed environment of the re-run in progress (set by rerun_all only)


class CopyError(Exception):
    """The working tree could not be laid over the copy; the message says why."""


def _parts(rel: str) -> list[str] | None:
    """The components of a repo-relative path, or None for one that could leave the repo or enter .git."""
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or rel.startswith("/") or any(p in ("..", ".git") for p in parts):
        return None
    return parts


def _linked(top: Path, parts: list[str]) -> str | None:
    """On Windows, the first folder on the way to the last part that is a link (a junction, a symlink), as a
    repo-relative path; None when none is or on another platform."""
    if not _NT:
        return None
    for i in range(1, len(parts)):
        try:
            if fsops.is_link(os.lstat(top.joinpath(*parts[:i]))):
                return "/".join(parts[:i])
        except OSError:
            return None
    return None


def _source_dir(top: Path, parts: list[str]) -> int | None:
    """An fd on the source folder holding the last part, opened without following any link; None if it is gone."""
    fd = fsops.open_dir(top)
    try:
        for name in parts[:-1]:
            nxt = fsops.open_dir(name, fd)
            os.close(fd)
            fd = nxt
    except OSError:
        os.close(fd)
        return None
    return fd


def _rmtree(path: Path) -> None:
    """Remove a folder with everything in it. On Windows a read-only file or folder is made writable first, and
    a link or junction is removed, never entered."""
    if not _NT:
        shutil.rmtree(path)
        return
    _writable_tree(path)
    shutil.rmtree(path, onerror=lambda func, where, _exc: _retry(func, where))


def _writable_tree(root) -> None:
    """Clear the read-only flag on every file and folder under root (Windows), never following a link or junction."""
    for dirpath, dirnames, filenames in os.walk(root):
        for name in list(dirnames):
            path = os.path.join(dirpath, name)
            if _is_link(path):
                dirnames.remove(name)
            else:
                _make_writable(path)
        for name in filenames:
            path = os.path.join(dirpath, name)
            if not _is_link(path):
                _make_writable(path)


def _is_link(path) -> bool:
    """Whether path is a link or a junction; a path that is gone is not."""
    try:
        return fsops.is_link(os.lstat(path))
    except OSError:
        return False


def _retry(func, path, quietly: bool = False) -> None:
    """rmtree's error hook on Windows: make the path writable and try the same call once more."""
    _make_writable(path)
    try:
        func(path)
    except OSError:
        if not quietly:
            raise


def _make_writable(path) -> None:
    """Clear the read-only flag of a file or folder; a failure is left for the removal to report."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _dest_dir(root: Path, parts: list[str]) -> int:
    """An fd on the copy folder for the last part, replacing any link or file in the way with a real folder."""
    fd = fsops.open_dir(root)
    for name in parts[:-1]:
        try:
            st = fsops.stat_at(name, fd)
            if not stat.S_ISDIR(st.st_mode):
                fsops.unlink_at(name, fd)
                raise FileNotFoundError
        except FileNotFoundError:
            fsops.mkdir_at(name, 0o755, fd)
        nxt = fsops.open_dir(name, fd)
        os.close(fd)
        fd = nxt
    return fd


def _remove(fd: int, name: str, where: Path) -> None:
    """Remove name from the folder fd (a real folder is removed whole); a missing name is fine."""
    try:
        st = fsops.stat_at(name, fd)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode) and not (_NT and fsops.is_link(st)):
        _rmtree(where)
    else:
        fsops.unlink_at(name, fd)


def _open_regular(src_fd: int, name: str) -> int | None:
    """An fd on a regular source file, opened without following a link or blocking on a FIFO; None otherwise."""
    fd = fsops.open_nofollow(name, os.O_RDONLY | fsops.NONBLOCK, src_fd)
    if stat.S_ISREG(os.fstat(fd).st_mode):
        return fd
    os.close(fd)
    return None


def _write(fd: int, name: str, dst_fd: int) -> None:
    """Copy the open source file into a new file in the copy folder, keeping its permission bits."""
    with os.fdopen(fd, "rb") as src:
        out = fsops.create_new(name, 0o600, dst_fd)
        with os.fdopen(out, "wb") as dst:
            shutil.copyfileobj(src, dst)
            if not _NT:  # NTFS has no permission bits to keep
                os.fchmod(dst.fileno(), stat.S_IMODE(os.fstat(src.fileno()).st_mode))


def _shown(rel: str) -> str:
    """A path for a message, with bytes that are not UTF-8 shown as replacement characters."""
    return os.fsencode(rel).decode("utf-8", errors="replace")


def _overlay(top: Path, copy: Path, letter: str, rel: str, room: int, skipped: list[str] | None = None) -> int | None:
    """Lay one uncommitted path over the copy and return the bytes laid, or None when it is skipped.

    On Windows a link or junction is never followed and not recreated (that needs a privilege): its path is added to
    `skipped`, which prepare_copy lists among the links.
    """
    parts = _parts(rel)
    if parts is None:
        return None
    name = parts[-1]
    if (found := _linked(top, parts)) is not None:
        if skipped is not None:
            skipped.append(found)
        return None
    src_fd = _source_dir(top, parts)
    src = None
    try:
        st = None
        if letter != "D":
            try:
                st = None if src_fd is None else fsops.stat_at(name, src_fd)
            except FileNotFoundError:
                st = None
            if st is None:
                raise CopyError(f"{_shown(rel)} is listed as changed but cannot be opened")
        link, size = None, 0
        if st is not None and _NT and fsops.is_link(st):
            if skipped is not None:
                skipped.append("/".join(parts))
            return None
        if st is not None and stat.S_ISLNK(st.st_mode):
            link = fsops.readlink_at(name, src_fd)
        elif st is not None and stat.S_ISREG(st.st_mode):
            src = _open_regular(src_fd, name)
            if src is None:
                return None
            size = os.fstat(src).st_size
            if size > room:
                raise CopyError("files not yet committed add up to more than 1 GiB")
        elif st is not None:
            return None
        dst_fd = _dest_dir(copy, parts)
        try:
            _remove(dst_fd, name, copy.joinpath(*parts))
            if link is not None:
                fsops.symlink_at(link, name, dst_fd)
            elif src is not None:
                fd, src = src, None
                _write(fd, name, dst_fd)
        finally:
            os.close(dst_fd)
        return size
    finally:
        if src is not None:
            os.close(src)
        if src_fd is not None:
            os.close(src_fd)


def _outside_links(copy: Path) -> tuple[str, ...]:
    """Links in the copy whose target is absolute or climbs out of it, lexically or through other links."""
    root = os.path.realpath(copy)
    found = []
    for dirpath, dirnames, filenames in os.walk(copy):
        if Path(dirpath) == copy and ".git" in dirnames:
            dirnames.remove(".git")
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            if _NT and not os.path.islink(path) and fsops.is_link(os.lstat(path)):
                # a junction or another reparse point: listed, and the walk does not go into it
                found.append(Path(os.path.relpath(path, copy)).as_posix())
                if name in dirnames:
                    dirnames.remove(name)
                continue
            if not os.path.islink(path):
                continue
            rel = os.path.relpath(path, copy)
            target = os.readlink(path)
            resolved = os.path.normpath(os.path.join(os.path.dirname(rel), target))
            real = os.path.realpath(path)
            escapes = os.path.commonpath([real, root]) != root
            if escapes or os.path.isabs(target) or resolved == ".." or resolved.startswith("../"):
                found.append(Path(rel).as_posix())
    return tuple(sorted(found))


def prepare_copy(repo: Path, dest: Path, commit: str | None = None) -> CopyInfo:
    """Copy the repo's commits into dest with no hooks (an empty repo and a fetch), check out the head commit, then lay
    the working tree over it; the repo is only read.

    With a commit, that commit is checked out instead and nothing is laid over it.
    """
    facts = repo_facts(repo)
    if not facts.has_commits:
        raise GitError(facts.problems[0])
    top = Path(git(repo, "rev-parse", "--show-toplevel").rstrip("\n"))
    dest = Path(dest).resolve()
    no_hooks = dest / ".git" / _NO_HOOKS
    # Not `git clone`: git 2.45.1 and later refuse to clone a repo whose own config sets a hooks folder, and every repo
    # with hooks of its own sets one. An empty repo made with no template is filled by a fetch of the real repo's HEAD,
    # branches and tags through the pack transport (no alternates, no hardlinks), and nothing is read from the real
    # repo's config. A fetch repacks what it copies as a clone did, so its time limit grows with the repo's size.
    try:
        git(top, "init", "-q", "--template=", "--", str(dest), also=(dest,))
        git(dest, "config", "core.hookspath", str(no_hooks), also=(top,))
        git(dest, "fetch", "-q", "--no-tags", "--update-head-ok", "--no-write-fetch-head", "--no-recurse-submodules",
            "--", str(top), "HEAD", "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*",
            file_transport=True, also=(top,), timeout=clone_timeout(top))
    except GitTimeout as exc:
        raise CloneTimeout(str(exc)) from exc
    no_hooks.mkdir()
    git(dest, "checkout", "-q", "-f", "--detach", commit or facts.head, also=(top,))
    _cut_ties(dest, top)
    if commit is not None:
        return CopyInfo(commit, (), ())
    laid, used, skipped = [], 0, []
    for letter, path in uncommitted(top):
        size = _overlay(top, dest, letter, path, _OVERLAY_CAP - used, skipped)
        if size is not None:
            used += size
            if not default_ignored(path):
                laid.append(path)
    return CopyInfo(facts.head, tuple(laid), tuple(sorted({*_outside_links(dest), *skipped})), _ignored_here(top))


def _cut_ties(dest: Path, top: Path) -> None:
    """Make the copy a repo that knows nothing of the real one: no remote (the clone names the real repo as `origin`, so
    code run in the copy could `git push`, `git fetch` or read its path), no reflog line saying where it was cloned
    from, no alternates or worktree link. A tie that is left after this is a refusal, never a run."""
    # the copy is made by a fetch from a path, so it has no remote; `remote` below proves it
    shutil.rmtree(dest / ".git" / "logs", ignore_errors=True)
    left = [name for name in ("objects/info/alternates", "objects/info/http-alternates", "commondir")
            if os.path.lexists(dest / ".git" / name)]
    remotes = git(dest, "remote", also=(top,)).strip()
    if not os.path.isdir(dest / ".git") or os.path.islink(dest / ".git") or left or remotes:
        raise CopyError("the copy still points at your real project" + (f" ({', '.join(left)})" if left else ""))


def _ignored_here(top: Path) -> tuple[str, ...]:
    """Up to 5 names of gitignored files or folders in the work tree, at its top two levels, that a clean copy does
    not have: build output and environments (data/detect.json `ignored_hint_skip`) are left out. Names only."""
    try:
        raw = git(top, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory", "--full-name")
    except GitError:
        return ()
    skip = set(_IGNORED_SKIP)
    found = []
    entries = sorted(e for e in raw.split("\0") if e)
    for entry in entries:
        if entry.endswith("/") and any(e != entry and e.startswith(entry) for e in entries):
            continue  # a folder git lists only because it holds a more specific ignored entry
        path = entry.rstrip("/")
        if path.count("/") <= 1 and not default_ignored(entry) and not any(p in skip for p in path.split("/")):
            found.append(path)
    return tuple(found[:5])


def _path_without_envs(repo: Path | None, run_root: Path) -> str:
    """The inherited PATH (absolute_path) without every folder that belongs to an environment the session may have
    activated: a virtualenv's bin or Scripts (its parent holds pyvenv.cfg), a conda environment's folder (it or its parent
    holds conda-meta), and a node_modules/.bin. Such a folder's programs (a fake `go` in a virtualenv's bin) would shadow
    the real toolchain. The re-run then adds only its own launchers."""
    kept = []
    for entry in absolute_path(repo, (run_root,), links=True).split(os.pathsep):
        here = Path(entry)
        parent = here.parent
        if ((parent / "pyvenv.cfg").is_file() or (here / "conda-meta").is_dir() or (parent / "conda-meta").is_dir()
                or (here.name == ".bin" and "node_modules" in here.parts)):
            continue
        kept.append(entry)
    return os.pathsep.join(kept) or os.defpath


def _env(run_root: Path, repo: Path | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    """The minimal env a step sees: PATH (none of it inside repo), LANG, and a HOME and TMPDIR inside the run folder."""
    home, tmp = run_root / "home", run_root / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    # an empty, relative or repo-internal entry would put a shim of the judged repo ahead of the real program
    env = {
        "PATH": _path_without_envs(repo, run_root),
        "LANG": os.environ.get("LANG") or "C.UTF-8",
        "HOME": str(home),
        "TMPDIR": str(tmp),
    }
    if _NT:
        env.update(windows_env(run_root, os.environ))
        for name in ("LOCALAPPDATA", "APPDATA"):  # a tool that makes a folder under them with a plain mkdir needs them to exist
            Path(env[name]).mkdir(exist_ok=True)
    if _DEPS is not None:
        # the installed environment's programs first; the hook keeps the repo's own code on the clean copy
        if _DEPS.shims is not None:  # launchers for the venv's python runners only: the venv's bin is never on the PATH
            env["PATH"] = str(_DEPS.shims) + os.pathsep + env["PATH"]
        env.update(rerun_deps.env_vars(_DEPS, run_root, rerun_deps.install_hook(run_root)))
    return {**env, **toolchain_env(os.environ), **(extra or {})}


def toolchain_env(parent) -> dict[str, str]:
    """Where the user's toolchains live, from data/rerun_env.json: a toolchain manager that finds its tools through HOME
    (rustup, pyenv, asdf, volta) cannot choose a version under the re-run's own HOME. Each is passed as the user has it
    set, else as the folder under the user's real home when that folder exists; a fixed setting stops a tool from
    installing anything into it."""
    found = {}
    real = parent.get("HOME") or parent.get("USERPROFILE") or os.path.expanduser("~")
    for name, folder in _ENV["toolchain_homes"].items():
        value = parent.get(name) or os.path.join(real, folder)
        if os.path.isabs(value) and os.path.isdir(value):
            found[name] = value
    if found:
        found.update(_ENV["toolchain_fixed"])
    return found


def windows_env(run_root: Path, parent) -> dict[str, str]:
    """What a step needs on Windows, from data/rerun_env.json: the system variables copied from the parent (Python
    does not start without SystemRoot), and the home and temp variables set to the run folder's own, so a step cannot
    read the real profile."""
    lower = {k.casefold(): (k, v) for k, v in parent.items()}
    env = {}
    for name in _ENV["windows_copy"]:
        if name.casefold() in lower:
            env[name] = lower[name.casefold()][1]
    for name, folder in _ENV["windows_run_folder"].items():
        env[name] = str(run_root / folder)
    return env


def absolute_entries(path: str) -> list[str]:
    """The entries of a PATH that name a place: an empty or relative entry (the default PATH on Windows holds ".")
    would search the checker's own working directory, which may be the judged repo, so it is dropped. On Windows an
    entry needs a drive or a share."""
    return [p for p in path.split(os.pathsep) if p and os.path.isabs(p) and (os.name != "nt" or os.path.splitdrive(p)[0])]


def find_program(name: str, path: str, pathext: str, workdir: Path) -> str | None:
    """The file CreateProcess would run for `name`, looked up in `path` only (never the checker's own folder or
    working directory) with the PATHEXT suffixes; a name with a separator is looked up below workdir. None if none."""
    exts = [e for e in pathext.split(";") if e]
    if any(c in name for c in "/\\") or os.path.isabs(name):
        folders = [os.path.dirname(os.path.join(workdir, name))]
        name = os.path.basename(name)
    else:
        folders = absolute_entries(path)
    suffix = os.path.splitext(name)[1].casefold()
    names = [name] if suffix in {e.casefold() for e in exts} else [name + e for e in exts]
    for folder in folders:
        for candidate in names:
            full = os.path.join(folder, candidate)
            if os.path.isfile(full):
                return full
    return None


def shim_reason(found: str) -> str | None:
    """The reason a program is refused when it is a .cmd or .bat shim; None for any other program."""
    suffix = os.path.splitext(found)[1].casefold()
    if suffix in _ENV["shim_suffixes"]:
        return _SHIM.format(program=os.path.basename(found), suffix=suffix)
    return None


_LAUNCH = Path(__file__).with_name("launch.py")
_RUNNERS = ("pytest", "unittest")
_VALUE_OPTIONS = ("-W", "-X")


def launcher_argv(argv: tuple[str, ...], fd: str = "-") -> tuple[str, ...] | None:
    """`python [options] -m pytest|unittest ...` as the launcher's argument list (launch.py), which imports the runner
    before the repo's folder joins sys.path; None for any other command. The options before -m are kept."""
    if not argv or not _is_python(argv[0]):
        return None
    for i in range(1, len(argv)):
        if argv[i] == "-m":
            if i + 1 < len(argv) and argv[i + 1] in _RUNNERS:
                return (*argv[:i], "-I", str(_LAUNCH), argv[i + 1], fd, *argv[i + 2:])
            return None
        if not argv[i].startswith("-") and argv[i - 1] not in _VALUE_OPTIONS:
            return None  # a script or a program argument comes first: not `python -m <runner>`
    return None


class _Capture:
    """A step's output on POSIX: a pipe a thread reads, keeping the first and last bytes and dropping the middle, so a
    step that prints without end cannot fill the disk."""

    def __init__(self):
        """Open the pipe and start reading it."""
        self._r, self._w = os.pipe()
        self._head, self._tail, self._whole = bytearray(), bytearray(), True
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def fileno(self) -> int:
        """The end the step writes to."""
        return self._w

    def release(self) -> None:
        """Close this process's copy of the write end, so the reader sees the end once the step's processes are gone."""
        if self._w >= 0:
            os.close(self._w)
            self._w = -1

    def _read(self) -> None:
        """Read until the end of the pipe or until stopped."""
        while not self._stop.is_set():
            try:
                if not select.select([self._r], [], [], 0.2)[0]:
                    continue
                chunk = os.read(self._r, 1 << 16)
            except (OSError, ValueError):
                return
            if not chunk:
                return
            if self._whole:
                self._head += chunk
                if len(self._head) > 8 * _KEEP:
                    self._tail, self._whole = bytearray(self._head[-4 * _KEEP:]), False
                    del self._head[4 * _KEEP:]
            else:
                self._tail += chunk
                del self._tail[:-4 * _KEEP]

    def kept(self) -> str:
        """The output as text, keeping only its first and last _KEEP characters; stops the reader."""
        self.release()
        self._thread.join(_KILL_GRACE / 2)
        self._stop.set()
        self._thread.join(1.0)
        if self._r >= 0:
            os.close(self._r)
            self._r = -1
        if self._whole:
            text = self._head.decode("utf-8", errors="replace")
            if len(text) <= 2 * _KEEP:
                return text
            head, tail = text[:_KEEP], text[-_KEEP:]
        else:
            head = self._head.decode("utf-8", errors="replace")[:_KEEP]
            tail = self._tail.decode("utf-8", errors="replace")[-_KEEP:]
        return f"{head}\n[... output cut ...]\n{tail}"


def _kept(out) -> str:
    """The text a step wrote to its output sink: a pipe reader on POSIX, a file on Windows."""
    return out.kept() if isinstance(out, _Capture) else _read_kept(out)


def _kill_group(pgid: int) -> None:
    """SIGKILL every process left in a step's process group."""
    try:
        os.killpg(pgid, signals.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _hide_copy(text: str, run_root: Path) -> str:
    """text with the run folder's name replaced by <copy>. On Windows the folder also shows doubled backslashes
    (in a quoted file name) and its sub-paths use backslashes; both become the same text as on POSIX."""
    shown = text.replace(str(run_root), "<copy>")
    if _NT:
        shown = shown.replace(str(run_root).replace("\\", "\\\\"), "<copy>")
        shown = re.sub(r"<copy>((?:\\{1,2}[^\\\s'\"]+)+)", lambda m: "<copy>" + re.sub(r"\\+", "/", m.group(1)), shown)
    return shown


def _read_kept(f) -> str:
    """The output as text, keeping only its first and last _KEEP characters."""
    size = os.fstat(f.fileno()).st_size
    f.seek(0)
    if size <= 8 * _KEEP:
        text = f.read().decode("utf-8", errors="replace")
        if len(text) <= 2 * _KEEP:
            return text
        head, tail = text[:_KEEP], text[-_KEEP:]
    else:
        head = f.read(4 * _KEEP).decode("utf-8", errors="replace")[:_KEEP]
        f.seek(size - 4 * _KEEP)
        tail = f.read().decode("utf-8", errors="replace")[-_KEEP:]
    return f"{head}\n[... output cut ...]\n{tail}"


def _sweep(home: str) -> None:
    """SIGKILL this user's processes whose environment names the run's HOME; needs /proc, else does nothing."""
    if not os.path.isdir("/proc"):
        return
    needle, me, uid = b"HOME=" + os.fsencode(home), os.getpid(), os.getuid()
    for _ in range(_SWEEP_ROUNDS):
        killed = False
        for entry in os.listdir("/proc"):
            if not entry.isdigit() or int(entry) == me:
                continue
            try:
                if os.stat(f"/proc/{entry}").st_uid != uid:
                    continue
                with open(f"/proc/{entry}/environ", "rb") as f:
                    if needle not in f.read().split(b"\0"):
                        continue
                os.kill(int(entry), signals.SIGKILL)
                killed = True
            except OSError:
                continue
        if not killed:
            return


def _subreaper(on: bool) -> bool | None:
    """Turn the child-subreaper flag on or off (Linux); return its earlier value, or None where it is unavailable."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        flag = ctypes.c_int(0)
        if libc.prctl(_PR_GET_CHILD_SUBREAPER, ctypes.byref(flag), 0, 0, 0) != 0:
            return None
        if libc.prctl(_PR_SET_CHILD_SUBREAPER, int(on), 0, 0, 0) != 0:
            return None
        return bool(flag.value)
    except (OSError, AttributeError, TypeError):  # TypeError: CDLL(None) on Windows
        return None


def _process_tree() -> dict[int, list[int]]:
    """Every live process by parent, {parent: [children]}, read from /proc."""
    tree: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "rb") as f:
                ppid = int(f.read().rsplit(b")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        tree.setdefault(ppid, []).append(int(entry))
    return tree


def _reap_orphans(before: set[int]) -> None:
    """SIGKILL and reap what the step left behind in any session (setsid, env -i); this process adopted it."""
    if not os.path.isdir("/proc"):
        return
    me, deadline = os.getpid(), time.monotonic() + _KILL_GRACE
    while time.monotonic() < deadline:
        tree = _process_tree()
        found, queue = [], [c for c in tree.get(me, []) if c not in before]
        while queue:
            pid = queue.pop()
            found.append(pid)
            queue.extend(tree.get(pid, []))
        if not found:
            return
        for pid in found:
            try:
                os.kill(pid, signals.SIGKILL)
            except OSError:
                pass
        for pid in (c for c in tree.get(me, []) if c in found):
            try:
                os.waitpid(pid, os.WNOHANG)
            except OSError:
                pass
        time.sleep(0.02)


def _not_started(step: Step, reason: str) -> RawRun:
    """A step that never started, for a reason other than its program."""
    return RawRun(None, None, False, "", step.timeout, f"could not start: {reason}")


def _run_nt(step: Step, workdir: Path, env: dict[str, str], out) -> RawRun:
    """The step on Windows: no shell, started suspended, put in a job object, then let go. The job holds every
    process the step starts, so the timeout and the end of the step both end the whole tree. A .cmd or .bat is not
    run, and a step that cannot be put in a job is not run at all."""
    bare = not any(c in step.argv[0] for c in "/\\") and not os.path.isabs(step.argv[0])
    if bare and not absolute_entries(env["PATH"]):
        return _not_started(step, "`PATH` has no full folder path to look for the program in")
    found = find_program(step.argv[0], env["PATH"], env.get("PATHEXT") or _ENV["windows_default_pathext"], workdir)
    if found is None:
        return RawRun(127, None, False, f"{step.argv[0]}: command not found", step.timeout)
    if (reason := shim_reason(found)) is not None:
        return _not_started(step, reason)
    try:
        job = winfs.Job()
    except OSError as exc:
        return _not_started(step, f"could not group the processes: {exc.strerror or exc}")
    try:
        try:
            proc = winfs.start_in_job(job, step.argv, executable=found, cwd=workdir, env=env, stdout=out)
        except winfs.JobError as exc:
            return _not_started(step, str(exc.strerror))
        except OSError as exc:
            return RawRun(126, None, False, str(exc), step.timeout)
        timed_out = False
        try:
            proc.wait(timeout=step.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            job.terminate()
        try:
            code = proc.wait(timeout=_KILL_GRACE)
        except subprocess.TimeoutExpired:
            return RawRun(None, None, True, _read_kept(out), step.timeout, ("the step did not end after it was "
        "stopped"))
        if not job.wait_empty(_KILL_GRACE):
            return RawRun(None, None, timed_out, _read_kept(out), step.timeout,
                          "a process the step started did not end after it was stopped")
        return RawRun(code, None, timed_out, _read_kept(out), step.timeout)
    finally:
        job.close()


def _run_in(step: Step, workdir: Path, env: dict[str, str], out, keep: tuple[int, ...] = ()) -> RawRun:
    """Start the step in its own session writing to out; wait up to its timeout, then kill whatever it left behind.
    `keep` are descriptors the step inherits."""
    if _NT:
        return _run_nt(step, workdir, env, out)
    before = {c for c in _process_tree().get(os.getpid(), [])} if os.path.isdir("/proc") else set()
    earlier = _subreaper(True)
    try:
        return _run_started(step, workdir, env, out, before, keep)
    finally:
        if earlier is not None:
            _reap_orphans(before)
            _subreaper(earlier)


def _run_started(step: Step, workdir: Path, env: dict[str, str], out, before: set[int],
                 keep: tuple[int, ...] = ()) -> RawRun:
    """Popen the step, wait, killpg its group, sweep by HOME, then wait a bounded time for the step itself."""
    try:
        proc = subprocess.Popen(
            list(step.argv), cwd=workdir, env=env, stdin=subprocess.DEVNULL, stdout=out,
            stderr=subprocess.STDOUT, shell=False, start_new_session=True, pass_fds=keep,
        )
    except OSError as exc:
        if exc.filename != step.argv[0]:
            return _not_started(step, exc.strerror or str(exc))
        return RawRun(127 if isinstance(exc, FileNotFoundError) else 126, None, False, str(exc), step.timeout)
    finally:
        if isinstance(out, _Capture):
            out.release()
    timed_out = False
    try:
        proc.wait(timeout=step.timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        _kill_group(proc.pid)
        _sweep(env["HOME"])
    try:
        code = proc.wait(timeout=_KILL_GRACE)
    except subprocess.TimeoutExpired:
        return RawRun(None, None, True, _kept(out), step.timeout, "the step did not end after it was stopped")
    output = _kept(out)
    if code < 0:
        return RawRun(None, -code, timed_out, output, step.timeout)
    return RawRun(code, None, timed_out, output, step.timeout)


def _on_path(program: str, env: dict[str, str], workdir: Path) -> bool:
    """Whether the step's PATH holds a program of this name (on Windows with the PATHEXT suffixes)."""
    if _NT:
        return find_program(program, env["PATH"], env.get("PATHEXT") or _ENV["windows_default_pathext"], workdir) is not None
    return shutil.which(program, path=env["PATH"]) is not None


def python_fallback(step: Step, env: dict[str, str], workdir: Path) -> tuple[Step, str | None]:
    """The step to run and a note saying so when it was changed. A step that starts with `python` or `python3` and
    finds none on its PATH runs the same arguments with the other name, then `py -3`, then the checker's own Python
    (a host often has `python3` only). Any other program, and a Python that is there, is left alone."""
    name = step.argv[0]
    if name not in ("python", "python3") or _on_path(name, env, workdir):
        return step, None
    other = "python3" if name == "python" else "python"
    for argv, label in (((other,), other), (("py", "-3"), "py -3"), ((sys.executable,), "the check's own Python")):
        if (os.path.isfile(argv[0]) if argv[0] == sys.executable else _on_path(argv[0], env, workdir)):
            return dataclasses.replace(step, argv=(*argv, *step.argv[1:])), f"ran with {label}: {name} was not found"
    return step, None


def run_step(step: Step, workdir: Path, run_root: Path, repo: Path | None = None,
             extra_env: dict[str, str] | None = None) -> RawRun:
    """Run one step in its own session with no shell, no stdin and the minimal env; kill what it leaves behind."""
    if not os.path.isdir(workdir):
        return _not_started(step, "the copy of your files is gone")
    try:
        env = _env(run_root, repo, extra_env)
        ran, note = python_fallback(step, env, workdir)
        rec = stream.open_record() if launcher_argv(ran.argv) is not None else None
        # `python -m pytest` and `python -m unittest` start through launch.py: the repo cannot shadow the runner
        argv = launcher_argv(ran.argv, "-" if rec is None else str(rec.write_fd))
        launched = ran if argv is None else dataclasses.replace(ran, argv=argv)
        try:
            if _NT:
                # The output goes to the checker's own temp dir, which no step is told about.
                with tempfile.TemporaryFile() as out:
                    raw = _run_in(launched, workdir, env, out)
            else:
                cap = _Capture()
                try:
                    raw = _run_in(launched, workdir, env, cap, () if rec is None else (rec.write_fd,))
                finally:
                    cap.kept()  # a no-op when the run already read it; else it closes the pipe
        finally:
            facts = rec.finish() if rec is not None else None
        raw = dataclasses.replace(raw, record=facts)
        return dataclasses.replace(raw, ran=ran.argv) if note else raw
    except OSError as exc:
        return _not_started(step, exc.strerror or str(exc))


def classify(raw: RawRun, *, is_setup: bool, setup_configured: bool, tree: Path | None = None) -> tuple[str, str]:
    """The outcome (pass, failed or could_not_run) and its reason; a setup step that does not pass could not run.

    A run that exits 0 while its own output reports failures is failed, not a pass. A collection error is a failure
    when the code does not load (a SyntaxError, a name its own module lacks) and could not run when a module is not
    installed; tree is the copy the step ran in.
    """
    if raw.error is not None:
        return "could_not_run", raw.error
    if raw.timed_out:
        return "could_not_run", f"timed out after {raw.timeout} s"
    if raw.exit_code == 126:
        return "could_not_run", "exited 126 (not executable); never ran"
    if raw.exit_code == 127:
        return "could_not_run", "exited 127 (command not found); never ran"
    summary = summarize(raw.output) if not is_setup else None
    if raw.exit_code == 0:
        if summary is not None and summary.no_tests:
            return "could_not_run", "no tests collected"
        if summary is not None and ((summary.failed or 0) or (summary.errors or 0) or summary.contradicted):
            return "failed", "exit 0, but the output reports failures"
        return "pass", ""
    bad = "could_not_run" if is_setup else "failed"
    if raw.signal is not None:
        return bad, f"killed by signal {raw.signal}"
    if _toolchain_missing(raw.output):
        return "could_not_run", _TOOLCHAIN
    if summary is not None and summary.collection_error and not setup_configured:
        if tree is not None and _broken_code(raw.output, tree):
            return "failed", "the code does not load"
        return "could_not_run", "no set-up command is listed; the code did not load"
    # a failed exit of a runner with no summary of its own stays a failure, whatever else it printed
    if summary is not None and summary.no_tests and raw.exit_code == 1 and tree is not None \
            and _own_module_gone(raw.output, tree):
        return "failed", "the code does not load"
    if summary is not None and summary.no_tests and summary.runner is not None and not summary.collection_error:
        return "could_not_run", "no tests collected"
    return bad, f"exit {raw.exit_code}"


def _broken_code(output: str, tree: Path) -> bool:
    """Whether a pytest collection error says the repo's own code does not load (see testout.collection_cause)."""
    return collection_cause(output, os.path.realpath(tree),
                            lambda name: (tree / f"{name}.py").is_file() or (tree / name).is_dir()) == "code"


def _own_module_gone(output: str, tree: Path) -> bool:
    """Whether a pytest that crashed while it reported an import error (Python 3.15; it says "no tests ran" and exits 1,
    where a run with nothing to collect exits 5) ends its bare traceback in a module of the repo that is not there."""
    found = rerun_env.crashed_on(output)
    return found is not None and ((tree / f"{found}.py").is_file() or (tree / found).is_dir())


def _toolchain_missing(output: str) -> bool:
    """Whether the output is a toolchain manager saying it cannot find a tool (and no test summary was printed)."""
    if not any(re.search(rx, output, re.MULTILINE) for rx in _ENV["toolchain_messages"]):
        return False
    found = summarize(output)
    return found.passed is None and found.failed is None


def _missing_module(argv: tuple[str, ...], raw: RawRun) -> str | None:
    """For `python -m <module>` that stopped because the module is not installed: the one line saying so, naming the
    interpreter that ran. Nothing is installed by a re-run."""
    at = 2 if argv[1:2] == ("-3",) else 1
    if len(argv) < at + 2 or argv[at] != "-m" or not _is_python(argv[0]):
        return None
    module = argv[at + 1]
    if re.search(rf"No module named '?{re.escape(module)}\b", raw.output) is None:
        return None
    summary = summarize(raw.output)
    if summary.passed is not None or summary.failed is not None:
        return None  # tests ran: the text came from a test, not from the runner failing to start
    own = os.path.normcase(os.path.normpath(argv[0])) == os.path.normcase(os.path.normpath(sys.executable))
    interpreter = "the Python that runs session-verdict" if own else " ".join(argv[:at])
    return WORDS["missing_module"].format(module=module, interpreter=interpreter)


def _is_pytest(argv: tuple[str, ...]) -> int | None:
    """The index after which a --junitxml option can go: that of `pytest` or `py.test`, or of pytest after `-m`."""
    if Path(argv[0]).name in ("pytest", "py.test"):
        return 0
    for i in range(1, len(argv)):
        if argv[i] == "pytest" and argv[i - 1] == "-m" and _is_python(argv[0]):
            return i
    return None


def _is_python(program: str) -> bool:
    """Whether the program is a Python (`python`, `python3.12`, `python.exe`) or the Windows launcher `py`."""
    name = Path(program).name.casefold()
    return name.startswith("python") or name in ("py", "py.exe")


def _with_results(step: Step, run_root: Path, n: int) -> tuple[Step, Path | None]:
    """The step with a results file for pytest to write outside the copy, and that path; other commands unchanged."""
    at = _is_pytest(step.argv)
    if at is None:
        return step, None
    xml = run_root / f"results-{n}.xml"
    return dataclasses.replace(step, argv=(*step.argv[:at + 1], f"--junitxml={xml}", *step.argv[at + 1:])), xml


def _per_test(xml: Path | None, tree: Path, output: str) -> tuple[tuple[tuple[str, str], ...], bool]:
    """The per-test results of a pytest step, sorted, and whether its results file cannot be trusted: it is missing,
    unreadable, repeats a test, or counts differently from pytest's own summary line."""
    if xml is None:
        return (), False
    data = read_repo_file(xml, _RESULTS_CAP)
    found = None if data is None else junit_results(data, lambda p: os.path.isfile(tree / p) and not os.path.islink(tree / p))
    if found is None:
        return (), True
    bad = sum(v == "fail" for v in found.values())
    if pytest_totals(output) != (bad, len(found) - bad):
        return (), True
    return tuple(sorted((k, v) for k, v in found.items() if v != "skip")), False


def _code_checked(info: CopyInfo) -> str:
    """What code the re-run checked: the head alone, or the head plus uncommitted files."""
    if not info.uncommitted:
        return f"head {info.head[:7]}"
    return f"your files (commit {info.head[:7]} + {len(info.uncommitted)} uncommitted files)"


def _delete(run_root: Path) -> None:
    """Delete the run folder, first making every real folder in it writable; links are never followed."""
    if os.path.islink(run_root) or (_NT and _is_link(run_root)) or not os.path.isdir(run_root):
        return
    if _NT:
        _delete_nt(run_root)
        return
    os.chmod(run_root, 0o700)
    for dirpath, dirnames, _ in os.walk(run_root):
        for name in dirnames:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                try:
                    os.chmod(path, 0o700)
                except OSError:
                    pass
    shutil.rmtree(run_root, ignore_errors=True)


def _delete_nt(run_root: Path) -> None:
    """_delete on Windows: read-only files and folders are made writable, links and junctions are never entered."""
    _make_writable(run_root)
    _writable_tree(run_root)
    shutil.rmtree(run_root, onerror=lambda func, path, _exc: _retry(func, path, quietly=True))


def _digest(path: Path) -> str:
    """A fingerprint of one file as it stands: its content (or a link's target), never followed through a link."""
    try:
        st = os.lstat(path)
    except OSError:
        return "gone"
    if stat.S_ISLNK(st.st_mode):
        try:
            return "link " + os.readlink(path)
        except OSError:
            return "gone"
    if not stat.S_ISREG(st.st_mode):
        return "not a file"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return "unreadable"
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return "not a file"
        digest = hashlib.sha256()
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _hash(text: str) -> str:
    """The SHA-256 of a text."""
    return hashlib.sha256(text.encode("utf-8", errors="surrogateescape")).hexdigest()


_IGNORED_CAP = 200_000
_TOP_SKIP = frozenset({"index"})  # the index is read through `git status`; the checker's own git calls never write it


def _common_dir(top: Path) -> Path:
    """The repo's common git dir. `--git-path hooks` would follow core.hooksPath, which git calls here override."""
    found = git(top, "rev-parse", "--git-common-dir").strip()
    return Path(found) if os.path.isabs(found) else top / found


def _git_dir_files(common: Path, name: str) -> str:
    """A fingerprint of every file under one of the repo's own git folders (`hooks`, `info`, `objects/info`): what a
    planted hook, a planted alternates file or a `packs` list is."""
    root = common / name
    entries = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for file in sorted(filenames):
            path = os.path.join(dirpath, file)
            entries.append(f"{os.path.relpath(path, root)} {_digest(Path(path))}")
    return _hash("\n".join(entries))


def _git_dir_walk(root: Path) -> str:
    """A fingerprint of every file in the git dir except the object store and the reflogs (`objects/`, `logs/`, at any
    depth) and the index: HEAD, MERGE_HEAD, shallow, config, packed-refs, refs/, rebase-merge/, rebase-apply/,
    sequencer/, worktrees/, modules/ and the like. `objects/info` is read by _git_dir_files."""
    entries = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ("objects", "logs", "hooks", "info"))
        for file in sorted(filenames):
            if dirpath == str(root) and file in _TOP_SKIP:
                continue
            path = os.path.join(dirpath, file)
            entries.append(f"{os.path.relpath(path, root)} {_digest(Path(path))}")
    return _hash("\n".join(entries))


def _ignored_files(top: Path) -> dict[str, str]:
    """Every ignored file in the work tree (build output, environments, `.venv/x.pth`) as its size, modification time,
    status-change time (st_ctime_ns, which code cannot set back after a rewrite) and inode; more than _IGNORED_CAP of them is a refusal, since a change among files not looked at could not be seen."""
    raw = git(top, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--full-name")
    found: dict[str, str] = {}
    skip = rerun_deps.watched_elsewhere(_DEPS, top) if _DEPS is not None else ()
    for rel in (e for e in raw.split("\0") if e):
        if skip and rel.startswith(skip):
            continue
        if len(found) >= _IGNORED_CAP:
            raise RepoChanged(f"could not check all files: more than {_IGNORED_CAP} git-ignored files in the project")
        try:
            st = os.lstat(top / rel)
        except OSError:
            found[f"ignored file {_shown(rel)}"] = "gone"
            continue
        found[f"ignored file {_shown(rel)}"] = f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_ino}"
    return found


def repo_state(top: Path) -> dict[str, str]:
    """What a re-run must leave as it found it in the real repo, as a name for each part and a fingerprint of it: HEAD,
    the branches and tags, which files differ and how (the index), git's config, its hooks and info files, and the
    content of every uncommitted file. The checker only reads the repo; code run in the copy has no reason to change
    any of it."""
    common = _common_dir(top)  # asked once: nothing but these reads runs while one state is taken
    state = {
        "HEAD": git(top, "rev-parse", "HEAD").strip(),
        "branches and tags": _hash(git(top, "for-each-ref") + git(top, "symbolic-ref", "-q", "HEAD", check=False)),
        "the index": _hash(git(top, "status", "--porcelain=v2", "-z", "--untracked-files=all",
                               "--ignore-submodules=dirty")),
        "git config": _hash(git(top, "config", "--local", "-z", "--list", check=False)),
        "git hooks": _git_dir_files(common, "hooks"),
        "git info files": _git_dir_files(common, "info"),
        "git object info files": _git_dir_files(common, "objects/info"),
        "git files (HEAD, MERGE_HEAD, shallow, rebase-merge, modules, refs, ...)": _git_dir_walk(common),
    }
    state.update(_ignored_files(top))
    for _letter, path in uncommitted(top):
        parts = _parts(path)
        state[f"file {_shown(path)}"] = _digest(top.joinpath(*parts)) if parts else "skipped"
    return state


_SITE_CODE = ("import importlib.util, json, site, sys, sysconfig; print(json.dumps({'dirs': [*site.getsitepackages(), "
              "sysconfig.get_path('purelib'), sysconfig.get_path('platlib')], 'magic': importlib.util.MAGIC_NUMBER.hex(), "
              "'tag': sys.implementation.cache_tag}))")
_SITE_CAP = 500_000


def _pyc_is_python_own(path: str, rel: str, folder: str, magic: bytes, tag: str, now: dict, before: dict, key) -> bool:
    """Whether a `.pyc` that was not there before the run is one Python itself writes: it sits in `__pycache__` as
    `<module>.<tag>.pyc` beside a `.py` that is unchanged since the first look, and its header is a timestamp pyc of this
    Python (magic, flags 0, the source's modification time and size). A forged file with a copied header passes this:
    the check only keeps ordinary imports from reading as changes, and SECURITY.md says so."""
    head, name = os.path.split(rel)
    stem, _, rest = name.partition(".")
    if os.path.basename(head) != "__pycache__" or rest != f"{tag}.pyc":
        return False
    src_rel = os.path.join(os.path.dirname(head), stem + ".py")
    src = os.path.join(folder, src_rel)
    try:
        st = os.lstat(src)
        with open(path, "rb") as f:
            header = f.read(16)
    except OSError:
        return False
    same = f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"
    if before.get(key(src_rel)) != same or len(header) < 16:
        return False
    return (header[:4] == magic and header[4:8] == b"\0\0\0\0"
            and int.from_bytes(header[8:12], "little") == int(st.st_mtime) & 0xFFFFFFFF
            and int.from_bytes(header[12:16], "little") == st.st_size & 0xFFFFFFFF)


def startup_state(setting: Setting, env: dict[str, str], before: dict[str, str] | None = None) -> dict[str, str]:
    """Every file under the site-packages of each Python the steps start (at most 3) as its size, modification time and
    status-change time (stat only, no hashing), `.pyc` files included. Every run and the run at the base share these
    folders: a `.pth`, `sitecustomize.py`, an edited installed package (`_pytest/runner.py`) or a rewritten `.pyc` in one
    run runs in every later one. Given the look from before the run, a `.pyc` that is new and that Python writes itself
    for an unchanged source (see _pyc_is_python_own) is left out, so an ordinary first import is not a change. Best-effort:
    a Python that cannot be asked is skipped, and a 4th Python and up, or one a test starts itself, is not looked at."""
    seen: dict[str, str] = {}
    steps = (*setting.setup, *setting.commands)
    programs = list(dict.fromkeys(s.argv[0] for s in steps if s.argv and _is_python(s.argv[0])))
    for program in programs[:3]:
        found = shutil.which(program, path=env["PATH"]) if not os.path.isabs(program) else program
        if found is None or _NT:
            continue
        try:
            done = subprocess.run([found, "-I", "-c", _SITE_CODE], cwd=tempfile.gettempdir(), env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
            facts = json.loads(done.stdout.decode("utf-8", errors="replace") or "{}")
            folders, magic, tag = facts["dirs"], bytes.fromhex(facts["magic"]), facts["tag"]
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            continue
        label = f"in {os.path.basename(found)}'s site-packages"
        for folder in dict.fromkeys(f for f in folders if isinstance(f, str) and os.path.isdir(f)):
            def key(rel: str, label: str = label) -> str:
                return f"python package file {rel} ({label})"
            for dirpath, _dirs, filenames in os.walk(folder):
                for name in filenames:
                    if len(seen) >= _SITE_CAP:
                        raise RepoChanged(f"could not check all files: more than {_SITE_CAP} files in {label}")
                    path = os.path.join(dirpath, name)
                    rel = os.path.relpath(path, folder)
                    try:
                        st = os.lstat(path)
                    except OSError:
                        continue
                    if before is not None and name.endswith(".pyc") and key(rel) not in before and \
                            _pyc_is_python_own(path, rel, folder, magic, tag, seen, before, key):
                        continue
                    seen[key(rel)] = f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"
    return seen


def repo_moved(before: dict[str, str], after: dict[str, str]) -> str | None:
    """Naming what differs between two repo_state results (at most 5 names), or None when nothing does."""
    names = [name for name in dict.fromkeys([*before, *after]) if before.get(name) != after.get(name)]
    if not names:
        return None
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def _setup(setting: Setting, tree: Path, run_root: Path, checked: str, repo: Path | None = None,
           deadline: float | None = None) -> RerunResult:
    """Run the setup steps in order, stopping at the first that does not pass; one row named setup for them all."""
    for step in setting.setup:
        step = _clipped(step, deadline)
        if step.timeout <= 0:
            return RerunResult(SETUP, step.argv, "could_not_run", f"{step.name} {_late()}", None, None, None, None,
                               checked)
        raw = run_step(step, tree, run_root, repo)
        outcome, reason = classify(raw, is_setup=True, setup_configured=True)
        if outcome != "pass":
            return RerunResult(SETUP, step.argv, outcome, f"{step.name} {reason}", raw.exit_code, raw.signal, None,
                               None, checked)
    return RerunResult(SETUP, (), "pass", "", 0, None, None, None, checked)


class Interrupted(BaseException):
    """The check was told to stop (SIGTERM or SIGINT) while a re-run was going."""


def _on_signal(signum, _frame) -> None:
    """Signal handler: stop at once, through the same `finally` blocks that end a step's process group and delete the
    copy. The earlier handler is put back first, so a second signal ends the process as it would have."""
    signals.signal(signum, _earlier.pop(signum, signals.SIG_DFL))
    raise Interrupted(signals.Signals(signum).name)


_earlier: dict[int, object] = {}


def _catch_signals() -> bool:
    """Take SIGTERM and SIGINT for the re-run (main thread only); True when they were taken."""
    if threading.current_thread() is not threading.main_thread():
        return False
    try:
        for sig in (signals.SIGTERM, signals.SIGINT):
            _earlier[sig] = signals.signal(sig, _on_signal)
    except (ValueError, OSError):
        return False
    return True


def _release_signals() -> None:
    """Put back the handlers _catch_signals replaced and _on_signal has not."""
    for sig, handler in list(_earlier.items()):
        try:
            signals.signal(sig, handler)
        except (ValueError, OSError):
            pass
    _earlier.clear()


def _results_counts(xml: Path | None) -> tuple[int, int, int] | None:
    """(failed, passed, skipped) from a pytest results file, or None when there is none or it cannot be read."""
    data = None if xml is None else read_repo_file(xml, _RESULTS_CAP)
    return None if data is None else junit_counts(data)


def _results_check(xml: Path | None) -> tuple[str, str] | None:
    """For a pytest step that exited 0: None when its results file shows a clean run, else the outcome and reason that
    replace the pass. A missing or unreadable file, a failure it records, or no test that passed is not a pass."""
    if xml is None:
        return None
    counts = _results_counts(xml)
    if counts is None:
        return "could_not_run", ("pytest exited `0` but wrote no readable results file, so the pass cannot be "
                                "confirmed")
    failed, passed, skipped = counts
    if failed:
        return "failed", f"`exit 0`, but pytest's results file records {failed} failed"
    if passed == 0:
        return "could_not_run", "pytest exited 0 but no test passed" + (f" ({skipped} skipped)" if skipped else "")
    return None


def _is_unittest(argv: tuple[str, ...]) -> bool:
    """Whether the argument list is `python -m unittest ...`."""
    return any(argv[i] == "unittest" and argv[i - 1] == "-m" and _is_python(argv[0]) for i in range(1, len(argv)))


def _unittest_check(output: str) -> tuple[str, str] | None:
    """For a unittest step that exited 0: None when its own summary shows tests that passed, else the outcome and reason
    that replace the pass. No `Ran N tests` line, or no test that passed, is not a pass."""
    summary = summarize(output)
    if summary.runner != "unittest" or summary.passed is None:
        return "could_not_run", ("unittest exited `0` but printed no `Ran N tests` summary, so the pass cannot be "
                                "confirmed")
    if summary.passed == 0:
        return "could_not_run", "unittest exited 0 but no test passed" + (f" ({summary.skipped} skipped)" if summary.skipped else "")
    return None


def _judge(raw: RawRun, step: Step, tree: Path, xml: Path | None, setup_configured: bool,
           compare: bool = True) -> tuple[str, str]:
    """The outcome and reason of one command's run, from its exit, its output, (pytest) its results file and the
    runner's live record. `compare` says the results file is read with the live record's counts (a pytest run with its
    plugins off); a run with the user's plugins keeps only the record's failures and its end."""
    outcome, reason = classify(raw, is_setup=False, setup_configured=setup_configured, tree=tree)
    if outcome == "pass":
        if (checked := _results_check(xml) or (_unittest_check(raw.output) if _is_unittest(raw.ran or step.argv) else None)) is not None:
            outcome, reason = checked
        elif silent(raw.output, runner_words(step.argv)) and not has_tests(tree):
            outcome, reason = "could_not_run", ("no test seen: the output shows none and no test file was found in the "
                                                "project")
        elif raw.ran:
            reason = f"ran with {_label(raw.ran, step.argv)}: {step.argv[0]} was not found"
        if outcome == "pass" and (live := stream.contradiction(
                raw.record, raw.exit_code, _results_counts(xml) if compare else None)) is not None:
            outcome, reason = live
    if xml is not None and outcome == "failed" and raw.exit_code in _NO_PLUGIN_CODES and \
            not summarize(raw.output).collection_error:
        outcome, reason = "could_not_run", NEEDS_PLUGIN
    missing = _missing_module(raw.ran or step.argv, raw) if outcome == "failed" else None
    if missing is not None:
        outcome, reason = "could_not_run", missing
    return outcome, reason


def _label(ran: tuple[str, ...], argv: tuple[str, ...]) -> str:
    """What replaced the program of a step: `python3`, `py -3`, or the checker's own Python."""
    head = ran[: len(ran) - len(argv) + 1]
    return "the check's own Python" if head == (sys.executable,) else " ".join(head)


def _interrupted_row(step: Step, note: str, checked: str, ran: bool) -> RerunResult:
    """A step that was cut short or never started because the check was stopped."""
    where = "while it was running" if ran else "before it started"
    return RerunResult(step.name, step.argv, "could_not_run", f"the check was interrupted ({note}) {where}", None, None,
                       None, None, checked)


def rerun_all(repo: Path, setting: Setting, base: str | None = None, session_start: float | None = None,
              installs: tuple[str, ...] = ()) -> tuple[tuple[RerunResult, ...], CopyInfo | None]:
    """Run setup (one first row, named setup) then each command once in a fresh copy of the tree, then delete it.

    SIGTERM and SIGINT stop the running step's whole process group, delete the copy and end the re-run with a row for
    every step that did not finish, saying the check was interrupted, so a partial report can still be written. The
    steps are capped in number and in total time; a step past a cap could not run. With a base commit, a command that
    fails is run once more at the base, and the result says when the same tests fail there too.

    With the session's start time (epoch seconds) the re-run takes third-party dependencies from the developer's installed
    environment (rerun_deps): the repo's virtualenv and node_modules. An environment that changed during the session with
    no matching manifest or lockfile change refuses every step. Without a start time the clean copy is all there is.
    """
    global _DEPS
    taken = _catch_signals()
    run_root = Path(tempfile.mkdtemp(prefix="session-verdict-"))
    names = ([Step(SETUP, (), 0)] if setting.setup else []) + list(setting.commands)
    results: list[RerunResult] = []
    info: CopyInfo | None = None
    checked = ""
    running = None
    node_before = None  # the installed node_modules as the run began (None when none is linked)
    try:
        try:
            try:
                info = prepare_copy(repo, run_root / "tree")
                refused = None
                if session_start is not None:
                    tree = run_root / "tree"
                    found = rerun_deps.find(repo, os.environ, _path_without_envs(repo, run_root))
                    if found is not None:
                        found = rerun_deps.check(found, session_start, installs, base)
                    if found is not None and found.refused:
                        refused = found.refused
                    elif found is not None:
                        own, roots = rerun_deps.own_names(tree, found)
                        # the launchers of the venv's python runners serve every step, direct or through a shell (POSIX);
                        # on Windows python_shims is None and a Python step is rewritten by windows_venv_argv instead
                        shims = rerun_deps.python_shims(run_root, found.root) if found.root is not None else None
                        _DEPS = dataclasses.replace(found, own=own, roots=roots, shims=shims)
                        rerun_deps.link_node_modules(_DEPS, tree)
                        info = dataclasses.replace(info, deps=_DEPS.line())
                        if _DEPS.node is not None:
                            node_before = rerun_deps.node_state(_DEPS.node)
                site_env = _env(run_root, repo)
                before = repo_state(repo)
            except (UnsafeRepoConfig, CloneTimeout, RepoChanged):
                # a copy that did not finish in time is not a verdict on the work: the caller reports it as git not run
                raise
            except (GitError, OSError, CopyError) as exc:
                # the temporary folder's name differs each run and stays out of the report
                if isinstance(exc, OSError) and exc.errno is not None:
                    shown = f"[Errno {exc.errno}] {exc.strerror}"
                else:
                    shown = _hide_copy(str(exc), run_root)
                reason = f"could not copy the working tree: {shown}"
                return tuple(RerunResult(s.name, s.argv, "could_not_run", reason, None, None, None, None, "")
                             for s in names), None
            tree, checked = run_root / "tree", _code_checked(info)
            if refused is not None:
                why = f"{refused}; the new run did not use that setup (`--base` with a commit you type does)"
                return tuple(RerunResult(s.name, s.argv, "could_not_run", why, None, None, None, None, checked)
                             for s in names), info
            refusals: dict[str, str] = {}  # step name -> why it could not run here (Windows venv steps only)
            if _DEPS is not None and _DEPS.root is not None and os.name == "nt":
                # on Windows the venv is not on the PATH: a Python step runs the venv's python.exe by its absolute path, and a
                # step that needs the venv by name is refused by name (rerun_deps.windows_venv_argv)
                commands = []
                for step_ in setting.commands:
                    argv_, why_ = rerun_deps.windows_venv_argv(step_.argv, _DEPS.root)
                    if why_ is None:
                        commands.append(dataclasses.replace(step_, argv=argv_))
                    else:
                        commands.append(step_)
                        refusals[step_.name] = why_
                setting = dataclasses.replace(setting, commands=tuple(commands))
            started = time.monotonic()
            deadline = started + _MAX_SECONDS
            setup = None
            # setup steps may install into a Python's site-packages, so the look that the end is compared with is taken
            # after them; a change they made is not an error but it taints the run at the base (it runs in those too)
            site_pre = startup_state(setting, site_env) if setting.setup else None
            if setting.setup:
                running = names[0]
                setup = _setup(setting, tree, run_root, checked, repo, deadline)
                results.append(setup)
            site_before = startup_state(setting, site_env)
            tainted = repo_moved(site_pre, site_before) if site_pre is not None else None
            stopped = f"setup failed: {setup.reason}" if setup is not None and setup.outcome != "pass" else None
            for step in setting.commands:
                running = step
                limit = _limit(len(results) + 1, started)
                if stopped is not None or limit is not None:
                    results.append(RerunResult(step.name, step.argv, "could_not_run", stopped or limit, None, None, None,
                                               None, checked))
                    continue
                if step.name in refusals:
                    results.append(RerunResult(step.name, step.argv, "could_not_run", refusals[step.name], None, None, None,
                                               None, checked))
                    continue
                step = dataclasses.replace(step, timeout=min(step.timeout, max(1, int(deadline - time.monotonic()))))
                results.append(_command(step, tree, run_root, repo, len(results), bool(setting.setup), checked,
                                        deadline, base))
                running = None
            if base is not None and tainted is not None and any(r.outcome == "failed" for r in results):
                # a setup step changed what the Python starts with, and the base run starts with it too: whether the
                # same tests fail at the base cannot be told, and "fails at the base" is never claimed
                note = ("; not compared with the old code, because set-up changed Python's installed packages "
                       f"({tainted})")
                results = [dataclasses.replace(r, reason=r.reason + note) if r.outcome == "failed" else r
                           for r in results]
            elif base is not None and any(r.outcome == "failed" for r in results):
                running = Step("base", (), 0)
                results = _at_base(repo, setting, results, base, run_root, started, deadline)
            if node_before is not None and _DEPS is not None:
                # a write the run made into the developer's own node_modules (a whole-folder link lands there): not Done,
                # and every changed path is named so the developer can remove it
                written = rerun_deps.changed_in_node(node_before, rerun_deps.node_state(_DEPS.node))
                if written:
                    raise RepoChanged(("running again wrote into your installed packages, so it is not Done; "
                                      f"remove these: {', '.join(written[:10])}")
                                      + (f" and {len(written) - 10} more" if len(written) > 10 else ""))
            moved = repo_moved({**before, **site_before},
                               {**repo_state(repo), **startup_state(setting, site_env, site_before)})
            if moved is not None:
                # the re-run ran the change's own code; whatever it did to the real repo, no result of it can be trusted
                raise RepoChanged(f"the project changed while the check ran ({moved})")
            return tuple(results), info
        except Interrupted as stop:
            note = str(stop)
            print(f"session-verdict: stopped ({note}); the copy was deleted, so the report is partial",
                  file=sys.stderr)
            done = len(results)
            rest = names[done:]
            rows = [_interrupted_row(s, note, checked, running is not None and i == 0) for i, s in enumerate(rest)]
            return (*results, *rows), info
    finally:
        _DEPS = None
        try:
            _delete(run_root)
        finally:
            if taken:
                _release_signals()


def _failing(result: RerunResult) -> set[str]:
    """The ids of the tests a re-run row records as failing."""
    return {name for name, status in result.per_test if status == "fail"}


def _at_base(repo: Path, setting: Setting, results: list[RerunResult], base: str, run_root: Path,
             started: float, deadline: float | None = None) -> list[RerunResult]:
    """Run each failed command once at the base commit; a row whose failing tests all fail there too is marked, since
    the session did not break them. A base that cannot be checked out, or a command with no per-test results, leaves
    the row as it was."""
    # the base run has a folder of its own, with a random name and no fixed prefix, so the changed code cannot know it
    # while it runs: no HOME, TMPDIR or file the head run left behind can steer it
    own = Path(tempfile.mkdtemp(prefix="", dir=run_root))
    try:
        prepare_copy(repo, own / "tree", base)
        if _DEPS is not None:
            rerun_deps.link_node_modules(_DEPS, own / "tree")
    except UnsafeRepoConfig:
        raise
    except (GitError, OSError):
        return results
    steps = {step.name: step for step in setting.commands}
    out = []
    for n, result in enumerate(results):
        step = steps.get(result.name)
        if result.outcome != "failed" or step is None or not (here := _failing(result)) or _limit(n + 1, started):
            out.append(result)
            continue
        step = _clipped(step, deadline)
        if step.timeout <= 0:
            out.append(result)  # no time is left for the base run: the row stays as it was
            continue
        there = _command(step, own / "tree", own, repo, n + 100, bool(setting.setup), "", deadline)
        out.append(dataclasses.replace(result, fails_at_base=there.outcome == "failed" and here <= _failing(there)))
    return out


def _below(tree: Path, folder: str) -> Path:
    """The folder a step runs in: the copy's top, or the folder below it that detection named (never a link out)."""
    if not folder:
        return tree
    parts = _parts(folder)
    inside = tree.joinpath(*parts) if parts else tree
    return inside if parts and os.path.isdir(inside) and os.path.realpath(inside).startswith(os.path.realpath(tree)) else tree


def _late() -> str:
    """The reason for a step the time cap leaves no time to start."""
    if _MAX_SECONDS >= 3600:
        return f"limit: the steps together took more than {_MAX_SECONDS // 3600} hours"
    return f"limit: the steps together took more than {_MAX_SECONDS} s"


def _clipped(step: Step, deadline: float | None) -> Step:
    """The step with its timeout cut to the time left before the deadline (0 when none is left); no deadline, no cut."""
    if deadline is None:
        return step
    return dataclasses.replace(step, timeout=min(step.timeout, max(0, int(deadline - time.monotonic()))))


def _limit(position: int, started: float) -> str | None:
    """Why a step must not start: too many steps or too much time spent already; None when it may start."""
    if position > _MAX_STEPS:
        return f"limit: more than {_MAX_STEPS} steps"
    if time.monotonic() - started >= _MAX_SECONDS:
        return _late()
    return None


def _command(step: Step, tree: Path, run_root: Path, repo: Path, n: int, setup_configured: bool, checked: str,
             deadline: float | None = None, base: str | None = None) -> RerunResult:
    """One command's row; a step that loaded the repo's own code from outside the clean copy could not run."""
    result = _command_row(step, tree, run_root, repo, n, setup_configured, checked, deadline, base)
    bad = rerun_deps.leaks(run_root)
    if bad:
        (run_root / "deps-leaks.txt").unlink(missing_ok=True)
        why = (f"the new run loaded your project's code from outside the test copy ({', '.join(bad[:3])}). So the result is not "
               "about the copy.")
        return RerunResult(step.name, step.argv, "could_not_run", why, result.exit_code, result.signal, None, None, checked)
    return result


def _command_row(step: Step, tree: Path, run_root: Path, repo: Path, n: int, setup_configured: bool, checked: str,
                 deadline: float | None = None, base: str | None = None) -> RerunResult:
    """One command's row. A pytest step runs with plugin autoload off first, which gives trusted per-test results; one
    that does not pass that way runs again as the user has it, and that run decides."""
    tree = _below(tree, step.cwd)
    run, xml = _with_results(step, run_root, n)
    strict = xml is not None
    raw = run_step(run, tree, run_root, repo, _NO_AUTOLOAD if strict else None)
    outcome, reason = _judge(raw, step, tree, xml, setup_configured)
    plugins = False
    if strict and (outcome == "failed" or (outcome == "could_not_run" and raw.exit_code in _NO_PLUGIN_CODES)):
        run, xml = _with_results(_clipped(step, deadline), run_root, n + 1000)
        if run.timeout <= 0:
            return RerunResult(step.name, step.argv, "could_not_run", _late(), raw.exit_code, raw.signal, None, None,
                               checked)
        raw = run_step(run, tree, run_root, repo, None)
        outcome, reason = _judge(raw, step, tree, xml, setup_configured, compare=False)
        plugins = outcome == "pass"
        reason = PLUGIN_RUN if plugins else reason
    summary = summarize(raw.output)
    environment = False
    if outcome != "pass" and not plugins:
        cause = _environment(raw, step, tree, run_root, repo, summary)
        if cause is not None:
            # a reason the re-run already gave for a runner that is not installed is kept as it is
            keep = outcome == "could_not_run" and "is not installed" in reason
            outcome, reason, environment = "could_not_run", reason if keep else cause, True
    if outcome == "could_not_run" and raw.timed_out and not environment:
        narrowed = _affected_only(step, tree, run_root, repo, n, setup_configured, checked, deadline, reason, base)
        if narrowed is not None:
            return narrowed
    per_test = ((), False) if outcome == "could_not_run" or plugins else _per_test(xml, tree, raw.output)
    return RerunResult(step.name, step.argv, outcome, reason, raw.exit_code, raw.signal, summary.passed, summary.failed,
                       checked, summary.skipped, *per_test, environment=environment)


def _environment(raw: RawRun, step: Step, tree: Path, run_root: Path, repo: Path, summary) -> str | None:
    """The reason a run that did not pass could not run because of its environment (see rerun_env), else None."""
    argv = raw.ran or step.argv
    # the PATH a step saw, built without touching the run folder: a step may have deleted it
    found = bool(raw.ran) or _on_path(argv[0], {"PATH": _path_without_envs(repo, run_root),
                                                "PATHEXT": os.environ.get("PATHEXT", "")}, tree)
    failures = (summary.failed or 0) + (summary.errors or 0) if (summary.failed or summary.errors) else None
    if raw.exit_code not in (None, 0, 126, 127) \
            and (made := rerun_env.missing_made_file(repo, tree, raw.output, failures)) is not None:
        return made
    ignored = rerun_env.missing_env_files(repo) if raw.exit_code not in (None, 0, 126, 127) else ()
    return rerun_env.diagnose(argv, raw.output, raw.exit_code, found, failures, ignored, summary.passed,
                              lambda name: (tree / f"{name}.py").is_file() or (tree / name).is_dir())


def _affected_only(step: Step, tree: Path, run_root: Path, repo: Path, n: int, setup_configured: bool, checked: str,
                   deadline: float | None, why: str, base: str | None) -> RerunResult | None:
    """A pytest suite that timed out is run again on the tests the change touched, when the base is known and that is
    safe: a failure there is a real failure; a pass there is never a pass of the suite, so it stays could_not_run, says
    which tests were run and that the rest was not, and so can never make a verdict Done. None when it does not apply."""
    files = affected_tests(repo, tree, base) if base and _is_pytest(step.argv) is not None else ()
    if not files:
        return None
    small = _clipped(dataclasses.replace(step, argv=(*step.argv, *files)), deadline)
    if small.timeout <= 0:
        return None
    small = dataclasses.replace(small, timeout=min(small.timeout, max(60, step.timeout // 4)))
    run, xml = _with_results(small, run_root, n + 2000)
    raw = run_step(run, _below(tree, step.cwd), run_root, repo, _NO_AUTOLOAD if xml is not None else None)
    outcome, reason = _judge(raw, small, _below(tree, step.cwd), xml, setup_configured)
    summary = summarize(raw.output)
    named = ", ".join(f"`{f}`" for f in files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
    if outcome == "failed":
        per_test = _per_test(xml, tree, raw.output)
        return RerunResult(step.name, step.argv, "failed", (f"{reason}; only the affected tests ran again ({named}), "
                                                           f"because the whole suite {why}"), raw.exit_code, raw.signal, summary.passed, summary.failed,
                           checked, summary.skipped, *per_test)
    if outcome == "pass":
        return RerunResult(step.name, step.argv, "could_not_run",
                           (f"{rerun_env.PREFIX}the whole suite {why}; only the affected tests ran again ({named}) and passed, the rest "
                           "did not run"), raw.exit_code, raw.signal,
                           summary.passed, summary.failed, checked, summary.skipped, environment=True)
    return None



def affected_tests(repo: Path, tree: Path, base: str) -> tuple[str, ...]:
    """The test files the change since base touched, and the test files named for the modules it touched (foo.py ->
    test_foo.py or foo_test.py anywhere in the copy). Files only, in the copy, never outside it; sorted."""
    try:
        changed = [p for p in git(repo, "diff", "--name-only", "-z", "--diff-filter=AMR", base, "HEAD").split("\0") if p]
    except GitError:
        return ()
    names = set()
    for rel in changed:
        stem = rel.rsplit("/", 1)[-1]
        if not stem.endswith(".py"):
            continue
        stem = stem[:-3]
        if stem.startswith("test_") or stem.endswith("_test"):
            names.add(rel)
            continue
        for pattern in (f"test_{stem}.py", f"{stem}_test.py"):
            for hit in tree.rglob(pattern):
                if hit.is_file() and not hit.is_symlink():
                    names.add(hit.relative_to(tree).as_posix())
    return tuple(sorted(p for p in names if (tree / p).is_file() and not (tree / p).is_symlink()))
