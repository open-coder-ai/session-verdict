"""The re-run: configured steps run in a throwaway copy of the working tree, with no shell and a minimal env."""
from __future__ import annotations

import ctypes
import dataclasses
import json
import os
import re
import shutil
import signal as signals
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import fsops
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
from .testout import junit_results, pytest_totals, summarize

_KEEP = 32000
_RESULTS_CAP = 1 << 25
# an installed plugin could rewrite outcomes, so a pytest step runs with plugin autoload off
# pytest's exit codes for an interrupted run, an internal error and a usage error: what a missing plugin gives
NEEDS_PLUGIN = "the re-run disables installed pytest plugins; this suite needs one"
_NO_PLUGIN_CODES = frozenset({2, 3, 4})
_NO_AUTOLOAD = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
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
_SHIM = ("{program} is a {suffix} file; the re-run does not run .cmd or .bat files, because they need cmd.exe and its "
         "argument quoting. Pin the python, node or .exe form of the command in the per-repo file in "
         "session-verdict's state folder")


@dataclass(frozen=True)
class CopyInfo:
    """What the copy holds: the head commit, the uncommitted paths laid over it, and links pointing out of it."""

    head: str
    uncommitted: tuple[str, ...]
    outside_links: tuple[str, ...]


@dataclass(frozen=True)
class RawRun:
    """How one step ended; timeout is the step's limit in seconds."""

    exit_code: int | None
    signal: int | None
    timed_out: bool
    output: str
    timeout: int | None = None
    error: str | None = None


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
                raise CopyError("uncommitted files exceed 1 GiB")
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


def prepare_copy(repo: Path, dest: Path) -> CopyInfo:
    """Clone the head commit into dest with no hooks, then lay the working tree over it; the repo is only read."""
    facts = repo_facts(repo)
    if not facts.has_commits:
        raise GitError(facts.problems[0])
    top = Path(git(repo, "rev-parse", "--show-toplevel").rstrip("\n"))
    dest = Path(dest).resolve()
    no_hooks = dest / ".git" / _NO_HOOKS
    # a clone repacks what it copies, so its time limit grows with the repo's size
    try:
        git(top, "clone", "-q", "--no-local", "--no-checkout", "--template=", "--config", f"core.hooksPath={no_hooks}",
            "--", str(top), str(dest), file_transport=True, also=(dest,), timeout=clone_timeout(top))
    except GitTimeout as exc:
        raise CloneTimeout(str(exc)) from exc
    no_hooks.mkdir()
    git(dest, "checkout", "-q", "-f", "--detach", facts.head, also=(top,))
    laid, used, skipped = [], 0, []
    for letter, path in uncommitted(top):
        size = _overlay(top, dest, letter, path, _OVERLAY_CAP - used, skipped)
        if size is not None:
            laid.append(path)
            used += size
    return CopyInfo(facts.head, tuple(laid), tuple(sorted({*_outside_links(dest), *skipped})))


def _env(run_root: Path, repo: Path | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    """The minimal env a step sees: PATH (none of it inside repo), LANG, and a HOME and TMPDIR inside the run folder."""
    home, tmp = run_root / "home", run_root / "tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    # an empty, relative or repo-internal entry would put a shim of the judged repo ahead of the real program
    env = {
        "PATH": absolute_path(repo, (run_root,), links=True),
        "LANG": os.environ.get("LANG") or "C.UTF-8",
        "HOME": str(home),
        "TMPDIR": str(tmp),
    }
    if _NT:
        env.update(windows_env(run_root, os.environ))
    return {**env, **(extra or {})}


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
        return _not_started(step, "no absolute entry is left on PATH to look for the program in")
    found = find_program(step.argv[0], env["PATH"], env.get("PATHEXT") or _ENV["windows_default_pathext"], workdir)
    if found is None:
        return RawRun(127, None, False, f"{step.argv[0]}: command not found", step.timeout)
    if (reason := shim_reason(found)) is not None:
        return _not_started(step, reason)
    try:
        job = winfs.Job()
    except OSError as exc:
        return _not_started(step, f"could not create a job object: {exc.strerror or exc}")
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
            return RawRun(None, None, True, _read_kept(out), step.timeout, "the step did not end after it was killed")
        if not job.wait_empty(_KILL_GRACE):
            return RawRun(None, None, timed_out, _read_kept(out), step.timeout,
                          "a process the step started did not end after it was killed")
        return RawRun(code, None, timed_out, _read_kept(out), step.timeout)
    finally:
        job.close()


def _run_in(step: Step, workdir: Path, env: dict[str, str], out) -> RawRun:
    """Start the step in its own session writing to out; wait up to its timeout, then kill whatever it left behind."""
    if _NT:
        return _run_nt(step, workdir, env, out)
    before = {c for c in _process_tree().get(os.getpid(), [])} if os.path.isdir("/proc") else set()
    earlier = _subreaper(True)
    try:
        return _run_started(step, workdir, env, out, before)
    finally:
        if earlier is not None:
            _reap_orphans(before)
            _subreaper(earlier)


def _run_started(step: Step, workdir: Path, env: dict[str, str], out, before: set[int]) -> RawRun:
    """Popen the step, wait, killpg its group, sweep by HOME, then wait a bounded time for the step itself."""
    try:
        proc = subprocess.Popen(
            list(step.argv), cwd=workdir, env=env, stdin=subprocess.DEVNULL, stdout=out,
            stderr=subprocess.STDOUT, shell=False, start_new_session=True,
        )
    except OSError as exc:
        if exc.filename != step.argv[0]:
            return _not_started(step, exc.strerror or str(exc))
        return RawRun(127 if isinstance(exc, FileNotFoundError) else 126, None, False, str(exc), step.timeout)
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
        return RawRun(None, None, True, _read_kept(out), step.timeout, "the step did not end after it was killed")
    output = _read_kept(out)
    if code < 0:
        return RawRun(None, -code, timed_out, output, step.timeout)
    return RawRun(code, None, timed_out, output, step.timeout)


def run_step(step: Step, workdir: Path, run_root: Path, repo: Path | None = None,
             extra_env: dict[str, str] | None = None) -> RawRun:
    """Run one step in its own session with no shell, no stdin and the minimal env; kill what it leaves behind."""
    if not os.path.isdir(workdir):
        return _not_started(step, "the copy of the working tree is gone")
    try:
        env = _env(run_root, repo, extra_env)
        # The output goes to the checker's own temp dir, which no step is told about.
        with tempfile.TemporaryFile() as out:
            return _run_in(step, workdir, env, out)
    except OSError as exc:
        return _not_started(step, exc.strerror or str(exc))


def classify(raw: RawRun, *, is_setup: bool, setup_configured: bool) -> tuple[str, str]:
    """The outcome (pass, failed or could_not_run) and its reason; a setup step that does not pass could not run."""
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
        return "pass", ""
    bad = "could_not_run" if is_setup else "failed"
    if raw.signal is not None:
        return bad, f"killed by signal {raw.signal}"
    if summary is not None and summary.collection_error and not setup_configured:
        return "could_not_run", "no setup configured; collection error"
    if summary is not None and summary.no_tests and not summary.collection_error:
        return "could_not_run", "no tests collected"
    return bad, f"exit {raw.exit_code}"


def _missing_module(argv: tuple[str, ...], raw: RawRun) -> str | None:
    """For `python -m <module>` that stopped because the module is not installed: the one line saying so. Nothing is
    installed by a re-run."""
    if len(argv) < 3 or argv[1] != "-m" or not Path(argv[0]).name.startswith("python"):
        return None
    module = argv[2]
    if re.search(rf"No module named '?{re.escape(module)}\b", raw.output) is None:
        return None
    summary = summarize(raw.output)
    if summary.passed is not None or summary.failed is not None:
        return None  # tests ran: the text came from a test, not from the runner failing to start
    from .detect import WORDS

    return WORDS["missing_module"].format(module=module)


def _is_pytest(argv: tuple[str, ...]) -> int | None:
    """The index after which a --junitxml option can go: that of `pytest` or `py.test`, or of pytest after `-m`."""
    if Path(argv[0]).name in ("pytest", "py.test"):
        return 0
    for i in range(1, len(argv)):
        if argv[i] == "pytest" and argv[i - 1] == "-m" and Path(argv[0]).name.startswith("python"):
            return i
    return None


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
    return f"working tree (head {info.head[:7]} + {len(info.uncommitted)} uncommitted files)"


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


def _setup(setting: Setting, tree: Path, run_root: Path, checked: str, repo: Path | None = None) -> RerunResult:
    """Run the setup steps in order, stopping at the first that does not pass; one row named setup for them all."""
    for step in setting.setup:
        raw = run_step(step, tree, run_root, repo)
        outcome, reason = classify(raw, is_setup=True, setup_configured=True)
        if outcome != "pass":
            return RerunResult(SETUP, step.argv, outcome, f"{step.name} {reason}", raw.exit_code, raw.signal, None,
                               None, checked)
    return RerunResult(SETUP, (), "pass", "", 0, None, None, None, checked)


def rerun_all(repo: Path, setting: Setting) -> tuple[tuple[RerunResult, ...], CopyInfo | None]:
    """Run setup (one first row, named setup) then each command once in a fresh copy of the tree, then delete it."""
    run_root = Path(tempfile.mkdtemp(prefix="session-verdict-"))
    try:
        try:
            info = prepare_copy(repo, run_root / "tree")
        except (UnsafeRepoConfig, CloneTimeout):
            # a copy that did not finish in time is not a verdict on the work: the caller reports it as git not run
            raise
        except (GitError, OSError, CopyError) as exc:
            # the temporary folder's name differs each run and stays out of the report
            if isinstance(exc, OSError) and exc.errno is not None:
                shown = f"[Errno {exc.errno}] {exc.strerror}"
            else:
                shown = _hide_copy(str(exc), run_root)
            reason = f"could not copy the working tree: {shown}"
            names = ([(SETUP, ())] if setting.setup else []) + [(s.name, s.argv) for s in setting.commands]
            return tuple(
                RerunResult(name, argv, "could_not_run", reason, None, None, None, None, "") for name, argv in names
            ), None
        tree, checked = run_root / "tree", _code_checked(info)
        setup = _setup(setting, tree, run_root, checked, repo) if setting.setup else None
        stopped = f"setup failed: {setup.reason}" if setup is not None and setup.outcome != "pass" else None
        results = [setup] if setup is not None else []
        for step in setting.commands:
            if stopped is not None:
                results.append(RerunResult(step.name, step.argv, "could_not_run", stopped, None, None, None, None, checked))
                continue
            run, xml = _with_results(step, run_root, len(results))
            raw = run_step(run, tree, run_root, repo, _NO_AUTOLOAD if xml is not None else None)
            outcome, reason = classify(raw, is_setup=False, setup_configured=bool(setting.setup))
            summary = summarize(raw.output)
            if xml is not None and outcome == "failed" and raw.exit_code in _NO_PLUGIN_CODES and \
                    not summary.collection_error:
                outcome, reason = "could_not_run", NEEDS_PLUGIN
            missing = _missing_module(step.argv, raw) if outcome == "failed" else None
            if missing is not None:
                outcome, reason = "could_not_run", missing
            per_test = ((), False) if outcome == "could_not_run" else _per_test(xml, tree, raw.output)
            results.append(RerunResult(
                step.name, step.argv, outcome, reason, raw.exit_code, raw.signal, summary.passed, summary.failed,
                checked, summary.skipped, *per_test,
            ))
        return tuple(results), info
    finally:
        _delete(run_root)
