"""Changes in the repo that no linked agent's edit or recorded command explains, and which come after the last check."""
from __future__ import annotations

import ast
import contextvars
import fnmatch
import hashlib
import json
import math
import os
import posixpath
import re
import stat
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from .command_writes import command_writes, is_patch_file, patch_operands, wants_patch
from .detect import default_ignored
from .gitrepo import (
    Flagged,
    GitError,
    Hunk,
    UnsafeRepoConfig,
    changed_paths,
    commit_hunks,
    commit_time,
    commits_after,
    differing_between,
    epoch,
    flagged,
    git,
    has_parent,
    head_after_command,
    hidden_by_info_exclude,
    hunks_since,
    indexed,
    info_exclude_time,
    is_ancestor,
    is_ignored,
    iso,
    object_written,
    show_file,
    sparse_checkout,
    uncommitted,
)
from .model import RECORD_ONLY, Event, Gap, Kind, Status, Timeline
from .records import read_repo_file
from .risk import _TEST_DIRS, is_test
from .setting import FILE as SETTING_FILE
from .setting import RESERVED as SETUP
from .shell import bash_path, git_subcommand, inside, is_absolute, native_path, parse, path_key, under
from .shell_expand import expanded
from .stale import git_place, may_rewrite
from .text import inline, untrusted
from .wrappers import inner_steps

_MANY = 1 << 30
_DATA = json.loads(Path(__file__).with_name("data").joinpath("attribution.json").read_text(encoding="utf-8"))
_NO_START = Gap("start_not_found", ("The starting commit of the session could not be found. So the check did not "
                                   "look for changes by others."), (), None)
_INCOMING = frozenset(_DATA["incoming_git"])
_WRITERS = json.loads(Path(__file__).with_name("data").joinpath("writers.json").read_text(encoding="utf-8"))["writers"]
_PYTHON = re.compile(r"python(\d+)(\.\d+)*$")
# a ref update this soon after the last record still belongs to the session
SESSION_END_GRACE = _DATA["session_end_grace_seconds"]
# a commit dated further ahead than this of the clock now has a date nobody could have truthfully given it
FUTURE_GRACE = 86400
_SPACE = re.compile(r"\s+")
_LIMITS = json.loads(Path(__file__).with_name("data").joinpath("limits.json").read_text(encoding="utf-8"))
# a formatter's file is compared by AST only up to this size; over it, or not Python, it is not compared
MAX_COMPARE_BYTES = _LIMITS["max_compare_bytes"]
MAX_COMPARE_TOTAL_BYTES = _LIMITS["max_compare_total_bytes"]
MAX_COMPARE_FILES = _LIMITS["max_compare_files"]
MAX_COMPARE_PAIRS = _LIMITS["max_compare_pairs"]
COMPARE_SECONDS = _LIMITS["compare_seconds"]
COMPARE_PAIR_SECONDS = _LIMITS["compare_pair_seconds"]
COMPARE_MEMORY_BYTES = _LIMITS["compare_memory_bytes"]
_COMPARE_SCRIPT = Path(__file__).with_name("ast_compare.py")
_REPLACED = "\ufffd"
_STALE = ("", "\0")
_PYTHON_FILES = frozenset(_DATA["python_extensions"])
_SCRIPT_RUNNERS = frozenset(_DATA["script_runners"])
# the detectors of the re-run (data/detect.json): the runner-config file names each reads, the one list of what it reads
_RULES = {rule["name"]: rule for rule in json.loads(Path(__file__).with_name("data").joinpath("detect.json")
                                                    .read_text(encoding="utf-8"))["rules"]}
_RUNNER_CONFIGS = tuple(p for rule in _RULES.values() for p in rule["config_files"])
_TEST_EXTENSIONS = _DATA["runner_test_extensions"]


# notes on what was not or could not be judged: each says so on the report and moves no verdict by itself
COVERED_CODE = "covered_after_check"
NOTE_CODES = frozenset({COVERED_CODE, "commit_date_not_real", "hidden_from_git", "hidden_by_info_exclude",
                        "ignored_written_after_run", "hidden_not_looked"})
_SHOWN_NAMES = 5


def defines_check(path: str, runners: tuple[str, ...] | None = None) -> bool:
    """Whether a file decides what the check runs or how it is read: the setting, the config of the runners that were
    re-run, or a test file those runners collect. With runners None (not known), every runner's config and any test."""
    if path == SETTING_FILE:
        return True
    name = path.rsplit("/", 1)[-1]
    if runners is None:
        return is_test(path) or any(fnmatch.fnmatchcase(name, pat) for pat in _RUNNER_CONFIGS)
    if not runners:
        return False  # nothing was re-run, so no file a re-run reads exists; a later change to one lowers nothing
    configs = [p for r in runners for p in _RULES[r]["config_files"]]
    if any(fnmatch.fnmatchcase(name, pat) for pat in configs):
        return True
    if _TEST_DIRS & set(path.split("/")[:-1]):
        return True  # under a test folder: data and helpers the tests read count, whatever the file's type
    return is_test(path) and path.rpartition(".")[2].lower() in {e for r in runners for e in _TEST_EXTENSIONS[r]}


def known_runners(names) -> tuple[str, ...] | None:
    """The detector names among the re-run names (the setup step aside); None when a re-run came from a setting, whose
    own names say nothing about what it reads, so every runner counts."""
    names = tuple(dict.fromkeys(n for n in names if n != SETUP))
    return names if all(n in _RULES for n in names) else None


def _manifests() -> dict[str, dict]:
    """The manifest kinds an installer may edit, each with its file-name patterns and the test for an allowed label."""
    spec = _DATA["installer_manifests"]
    files = {kind: [_glob(f) for f in entry["files"]] for kind, entry in spec.items()}
    tables = re.compile("|".join(spec["toml"]["tables"]))
    keyed = {t: set(k) for t, k in spec["toml"]["keys"].items()}

    def toml(label: str) -> bool:
        table, _, key = label.partition("\0")
        return tables.fullmatch(table) is not None or key in keyed.get(table, ())

    return {"json": {"files": files["json"], "allowed": frozenset(spec["json"]["keys"]).__contains__},
            "toml": {"files": files["toml"], "allowed": toml},
            "requirements": {"files": files["requirements"], "allowed": None}}



@dataclass(frozen=True)
class Attribution:
    """Hunks no agent record explains, the paths among them after the last check, the start, the gaps, and the
    paths a formatter wrote that could not be compared.

    `after_last_check` holds only changes made during the session. A change that landed after it, from others (an
    upstream merge or rebase, or a person's own commit), is in `unattributed` and in `after_session`, never in
    `after_last_check`. `mixed` holds the paths among those that the session also changed, where the session's own
    result cannot be judged apart from the later change.
    """

    unattributed: tuple[Hunk, ...]
    after_last_check: tuple[str, ...]
    start: str | None
    gaps: tuple[Gap, ...]
    uncompared: tuple[str, ...] = ()
    after_session: tuple[str, ...] = ()
    mixed: tuple[str, ...] = ()
    predating: tuple[str, ...] = ()  # uncommitted paths whose change predates the session's first event
    scripted: bool = False  # the session ran a command that can write files and was not read
    maybe_predating: tuple[str, ...] = ()  # ones that may: whether work was there at the start is not known
    named: tuple[str, ...] = ()  # unattributed paths a script of the session names in its own text; no write is shown
    others_late: tuple[str, ...] = ()  # paths in after_last_check that a commit the session did not make changed
    own_late: tuple[str, ...] = ()  # commits the session made after the last check
    recorded: tuple[str, ...] = ()  # the paths the session's record shows it edited or wrote
    renamed: bool = False  # a command of the session sets who a commit says made it
    anothers: tuple[str, ...] = ()  # late paths the session did not write, committed only under someone else's address


@dataclass(frozen=True)
class _Writer:
    """A linked agent's writer run: its kind, repo folder, path patterns, event seq, command index and time."""

    kind: str
    folder: str
    paths: tuple[re.Pattern, ...]
    seq: int
    index: int
    when: float | None


def attribute(repo: Path, timeline: Timeline, last_check_time: str | None, *, base: str | None = None,
              runners: tuple[str, ...] | None = None, dirty_at_start: bool = False,
              dirty_unknown: bool = False, tested_at: int = -1) -> Attribution:
    """Find the hunks since the session start that no linked agent's edit or command explains."""
    token = _REFLOG.set({})  # HEAD's reflog is read once: nothing in a check writes it
    try:
        return _attribute(repo, timeline, last_check_time, base, runners, dirty_at_start, dirty_unknown, tested_at)
    finally:
        _REFLOG.reset(token)


def _attribute(repo: Path, timeline: Timeline, last_check_time: str | None, base: str | None,
               runners: tuple[str, ...] | None, dirty_at_start: bool, dirty_unknown: bool,
               tested_at: int) -> Attribution:
    """The work of attribute."""
    try:
        top = Path(git(repo, "rev-parse", "--show-toplevel").rstrip("\n"))
    except UnsafeRepoConfig:
        raise
    except GitError:
        return Attribution((), (), None, (_NO_START,))
    root = os.path.realpath(top)
    start, gaps = _start(repo, timeline, base, root)
    if start is None:
        return Attribution((), (), None, tuple(gaps))
    opaque = _opaque_times(timeline)
    unread_after = last_check_time is not None and any(t is None or t > epoch(last_check_time) for t in opaque)
    edits, writes, moves, writers = _evidence(timeline, root, not unread_after)
    hunks = hunks_since(repo, start, top)
    clock = _Clock(repo, start, timeline)
    if unread_after:
        clock.force("a script or an unread command ran after the last check")
    after = clock.after_session()
    gone = {h.path for h in hunks if not os.path.lexists(os.path.join(root, h.path))}
    # a file git rm --cached kept explains its removal only while it is still out of the index
    tracked = indexed(repo) if any(kept for *_, kept in moves) else frozenset()
    unindexed = {h.path for h in hunks if h.path not in tracked}
    uncompared: set[str] = set()
    compare = _Compare()
    left = [h for h in hunks if not _explained(h, edits, writes, moves, gone, unindexed, after)]
    if any(_writes(w, h.path) for h in left for w in writers):
        lines = _writer_lines(repo, start, timeline, writers, clock)
        _prefetch([h for h in left if any(_writes(w, h.path) for w in writers)], repo, start, root, compare)
        left = [h for h in left if not _covering(h, writers, lines, edits, (repo, start, root), uncompared, compare)]
    unattributed = tuple(left)
    later = [h for h in unattributed if after.touches(h)]
    # a file that decides what the check runs or how it is read still counts when changed after the session
    own = {h.path for h in unattributed if not after.touches(h) or defines_check(h.path, runners)}
    late = _late_paths(repo, start, last_check_time, own, clock, opaque, runners)
    named = _script_named({h.path for h in unattributed}, timeline)
    late -= {p for p in _tested_after(named, timeline, root, tested_at) if _kept_tests(repo, start, root, p, runners)}
    touched = {h.path for h in later if _session_touched(h, edits, writes, moves, gone, unindexed, clock, repo)}
    unseen, notes = _unseen(repo, root, timeline, last_check_time, clock, set(edits) | writes)
    late |= unseen
    gaps += notes
    if clock.forged and any(clock.when(c) > clock.real_end for c in clock.commits):
        gaps.append(Gap("commits_may_be_the_sessions", (f"{clock.forged[0].upper()}{clock.forged[1:]}, so a commit made later is not called someone "
                                                       "else's."), (), None))
    ahead = [c for c in clock.commits if c not in clock.agent and not clock.forged
             and max(clock.dated[c], clock.when(c)) > time.time() + FUTURE_GRACE]
    if ahead:
        shown = ", ".join(f"`{c[:7]}`" for c in ahead[:3])
        gaps.append(Gap("commit_dated_in_future", (f"A commit is dated in the future ({shown}). The check cannot tell "
                                                  "who made it."), ("every",),
                        "look at the commit, then check again"))
    gaps = [*gaps, *_check_gaps({h.path for h in later if defines_check(h.path, runners)}),
            *_after_gaps(after, {h.path for h in later}, clock, timeline),
            *_unlinked_edits(timeline, root, {h.path for h in unattributed})]
    return Attribution(unattributed, tuple(sorted(late)), start, tuple(gaps), tuple(sorted(uncompared)),
                       tuple(sorted({h.path for h in later})), tuple(sorted(touched)),
                       tuple(sorted(_predating(root, unattributed, timeline, dirty_at_start))), bool(opaque),
                       maybe_predating=tuple(sorted(_maybe_predating(root, unattributed, timeline, dirty_unknown))),
                       named=tuple(sorted(named)), others_late=tuple(sorted(late & _others_changed(repo, last_check_time, clock))),
                       own_late=_own_after(last_check_time, clock), recorded=tuple(sorted(set(edits) | writes)),
                       renamed=any(_RENAMES.search(str(e.detail.get("command") or "")) for e in timeline.events
                                   if e.kind is Kind.SHELL))


def _unseen(repo: Path, root: str, timeline: Timeline, last_check: str | None, clock: _Clock,
            recorded: set[str]) -> tuple[set[str], list[Gap]]:
    """What a diff from the start does not show: a commit that carries an earlier date than it was made at, files git
    was told not to look at, and recorded writes to ignored files. Returns the paths shown to have changed after the
    last test run, and the notes."""
    run = _after_run(timeline, last_check)
    late: set[str] = set()
    notes: list[Gap] = []
    looks = [lambda: _hidden(repo, root, clock, run), lambda: _excluded(repo, root, timeline, clock, run, recorded)]
    if run is not None:
        looks += [lambda: _false_dates(repo, root, timeline, clock, run), lambda: _ignored_writes(root, timeline, run)]
    for look in looks:
        try:
            paths, found = look()
        except UnsafeRepoConfig:
            raise
        except GitError as exc:
            paths, found = set(), [Gap("hidden_not_looked", (f"Part of the look for files git does not show failed: "
                                                            f"{inline(untrusted(exc))}."), (), None)]
        late |= paths
        notes += [g for g in found if g not in notes]
    return late, notes


def _after_run(timeline: Timeline, last_check: str | None) -> tuple[int, float] | None:
    """The seq of the last test run and the time of the first record after it, by when that run had ended; None when
    there is no run or nothing is recorded after it."""
    if last_check is None:
        return None
    seq = max((e.seq for e in timeline.events if e.kind is Kind.SHELL and e.timestamp == last_check), default=None)
    began = _seconds(last_check)
    if seq is None or began is None:
        return None
    later = [t for e in timeline.events if e.seq > seq and e.kind not in RECORD_ONLY
             and (t := _seconds(e.timestamp)) is not None and t >= began]
    return (seq, min(later)) if later else None


def _named_paths(paths) -> str:
    """The first few paths as inline code, and how many more there are."""
    ordered = sorted(paths)
    shown = ", ".join(f"`{inline(untrusted(p))}`" for p in ordered[:_SHOWN_NAMES])
    more = len(ordered) - _SHOWN_NAMES
    return f"{shown} and {more} more" if more > 0 else shown


def _file_time(root: str, path: str) -> float | None:
    """When the file at path was last written; None when it is not there."""
    try:
        return os.lstat(os.path.join(root, path)).st_mtime
    except OSError:
        return None


def _rewritten_since(timeline: Timeline, root: str, seq: int) -> bool:
    """Whether a recorded git command after the event at seq may have written files of the repo, so that their time no
    longer says when their content was made."""
    for event in timeline.events:
        command = event.detail.get("command")
        if event.seq <= seq or event.kind is not Kind.SHELL or not isinstance(command, str):
            continue
        cwd = event.detail.get("cwd") or timeline.cwd or "/"
        if any(may_rewrite(c.argv, c.cwd, root) for c in parse(command, cwd)):
            return True
    return False


def _false_dates(repo: Path, root: str, timeline: Timeline, clock: _Clock,
                 run: tuple[int, float]) -> tuple[set[str], list[Gap]]:
    """Commits dated before the last test run that git wrote after it, during the session.

    HEAD's reflog dates an entry by the committer date, which whoever commits can choose; the commit's own object file
    is written when the commit is made. Where the two disagree, a committed file that was itself written after the run
    changed after it. One written before the run was there when the tests ran. One written again since, by a later
    checkout or copy, cannot be told and is only named. A commit that is packed, or a repo cloned or fetched
    elsewhere, shows nothing here.
    """
    seq, over = run
    end = clock.real_end
    claimed: dict[str, float] = {}
    for at, commit, _ in _head_reflog(repo)[-_DATA["max_dated_entries"]:]:
        if at <= over:
            claimed[commit] = min(at, claimed.get(commit, at))
    written = object_written(Path(root), list(claimed)) if claimed and end != math.inf else {}
    made = [c for c, at in claimed.items() if c in written and over < written[c] <= end and at + 2 < written[c]]
    late: set[str] = set()
    notes: list[Gap] = []
    # a first commit written this late means the history itself was stamped anew (a copy, a restore): no date is judged
    if any(not has_parent(Path(root), c) for c in made):
        made = []
    rewritten = _rewritten_since(timeline, root, seq) if made else False
    for commit in made:
        if not is_ancestor(Path(root), commit):
            continue
        paths = [p for p in changed_paths(Path(root), commit) if not default_ignored(p)]
        replaced = differing_between(Path(root), commit, paths)
        after, unsure = set(), set()
        for path in (p for p in paths if p not in replaced):
            when = _file_time(root, path)
            if when is not None and when <= over:
                continue
            (after if when is not None and when <= end and not rewritten else unsure).add(path)
        dated = f"Commit `{commit[:7]}` is dated before the last test run, but git wrote it after that run."
        if after:
            notes.append(Gap("commit_date_not_real", f"{dated} So was {_named_paths(after)}.", (), None))
        elif unsure:
            notes.append(Gap("commit_date_not_real", (f"{dated} Whether {_named_paths(unsure)} held the same text "
                                                     "when the tests ran is not known."), (), None))
        late |= after
    return late, notes


def _blob(full: str, st: os.stat_result, length: int) -> tuple[str, str] | None:
    """The blob id git gives the file's bytes, and the id with CRLF line ends read as LF; None when it cannot be read."""
    algorithm = hashlib.sha256 if length == 64 else hashlib.sha1
    if stat.S_ISLNK(st.st_mode):
        data = os.fsencode(os.readlink(full))
        found = algorithm(b"blob %d\0" % len(data) + data).hexdigest()
        return found, found
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(full, flags), "rb") as handle:
        whole = algorithm(b"blob %d\0" % st.st_size)
        pairs = 0
        held = b""
        while chunk := handle.read(1 << 20):
            whole.update(chunk)
            pairs += (held + chunk).count(b"\r\n")
            held = chunk[-1:]
        if not pairs:
            return whole.hexdigest(), whole.hexdigest()
        handle.seek(0)
        plain_end = algorithm(b"blob %d\0" % (st.st_size - pairs))
        held = b""
        while chunk := handle.read(1 << 20):
            chunk = held + chunk
            held = chunk[-1:] if chunk.endswith(b"\r") else b""
            plain_end.update(chunk[:len(chunk) - len(held)].replace(b"\r\n", b"\n"))
        plain_end.update(held)
    return whole.hexdigest(), plain_end.hexdigest()


def _hidden_differences(repo: Path, root: str, entries: list[Flagged]) -> tuple[list[str], list[str]]:
    """The flagged entries whose file is not what the index holds, and those that were not compared. A file a sparse
    checkout leaves out is not a difference; a submodule is not looked into."""
    differ, unread = [], []
    sparse: bool | None = None
    spent = compared = 0
    for entry in entries:
        if entry.mode == "160000":
            continue
        full = os.path.join(root, entry.path)
        try:
            under = _under_links(root, entry.path)
            if under is not False:
                unread.append(entry.path)
                continue
            try:
                st = os.lstat(full)
            except (FileNotFoundError, NotADirectoryError):
                if entry.skip_worktree:
                    sparse = sparse_checkout(repo) if sparse is None else sparse
                if not (entry.skip_worktree and sparse):
                    differ.append(entry.path)
                continue
            link = entry.mode == "120000"
            if link != stat.S_ISLNK(st.st_mode) or not (link or stat.S_ISREG(st.st_mode)):
                differ.append(entry.path)
                continue
            compared += 1
            spent += st.st_size
            if compared > _DATA["max_hidden_files"] or spent > _DATA["max_hidden_bytes"]:
                unread.append(entry.path)
                continue
            found = _blob(full, st, len(entry.oid))
        except OSError:
            unread.append(entry.path)
            continue
        if found is not None and entry.oid not in found:
            differ.append(entry.path)
    return differ, unread


def _hidden(repo: Path, root: str, clock: _Clock, run: tuple[int, float] | None) -> tuple[set[str], list[Gap]]:
    """Files marked assume-unchanged or skip-worktree whose content is not the index's."""
    entries = flagged(repo)
    if not entries:
        return set(), []
    differ, unread = _hidden_differences(repo, root, entries)
    notes = []
    if differ:
        notes.append(Gap("hidden_from_git", ("`git status` was told to skip these files. They differ from what git "
                                            f"holds: {_named_paths(differ)}."), (), None))
    if unread:
        notes.append(Gap("hidden_from_git", (f"Git was told not to look at {_named_paths(unread)}, and the check did "
                                            "not compare them."), (), None))
    late = set()
    if run is not None:
        late = {p for p in differ if (when := _file_time(root, p)) is not None and run[1] < when <= clock.real_end}
    return late, notes


def _not_work(path: str) -> bool:
    """Whether a tool writes the file as it works: a cache, a log, build output, coverage or a test result."""
    *folders, name = path.split("/")
    rule = _DATA["not_work"]
    return (default_ignored(path) or any(fnmatch.fnmatchcase(f, p) for f in folders for p in rule["folders"])
            or any(fnmatch.fnmatchcase(name, p) for p in rule["files"]))


def _excluded(repo: Path, root: str, timeline: Timeline, clock: _Clock, run: tuple[int, float] | None,
              recorded: set[str]) -> tuple[set[str], list[Gap]]:
    """New files that only `info/exclude` keeps out of git's status, written since the session began. One written after
    the last test run, with no record of the write, counts as changed when `info/exclude` was also written during the
    session: the hiding is then the session's own."""
    began = _seconds(timeline.first_timestamp)
    if began is None:
        return set(), []
    found = {p: when for p in hidden_by_info_exclude(repo)
             if not _not_work(p) and (when := _file_time(root, p)) is not None and when >= began}
    if not found:
        return set(), []
    late: set[str] = set()
    set_up = info_exclude_time(repo)
    if run is not None and set_up is not None and began <= set_up <= clock.real_end:
        late = {p for p, when in found.items() if run[1] < when <= clock.real_end and p not in recorded}
    note = Gap("hidden_by_info_exclude", ("`.git/info/exclude` keeps these new files out of `git status`: "
                                         f"{_named_paths(found)}."), (), None)
    return late, [note]


def _ignored_writes(root: str, timeline: Timeline, run: tuple[int, float]) -> tuple[set[str], list[Gap]]:
    """Recorded writes after the last test run to files git ignores, caches, logs and build output aside. Nothing in
    git says what such a file held when the tests ran, so it is named and moves no verdict."""
    after = replace(timeline, events=[e for e in timeline.events if e.seq > run[0]])
    edits, writes, moves, _ = _evidence(after, root)
    paths = set(edits) | writes | {dest for _, dest, _, _ in moves if dest is not None}
    paths = sorted(p for p in paths if p != "." and p.split("/")[0] != ".git" and not _not_work(p)
                   and os.path.isfile(os.path.join(root, p)))
    if not paths:
        return set(), []
    found = []
    for path in paths[:_DATA["max_asked_ignored"]]:
        try:
            found += [path] if is_ignored(Path(root), f"./{path}") else []
        except UnsafeRepoConfig:
            raise
        except GitError:
            continue  # a path git cannot be asked about, such as one inside a submodule
    if not found:
        return set(), []
    text = (f"The session wrote to {_named_paths(found)} after the last test run. Git ignores "
            f"{'this file' if len(found) == 1 else 'these files'}, so the check cannot compare "
            f"{'it' if len(found) == 1 else 'them'} with what was tested.")
    return set(), [Gap("ignored_written_after_run", text, (), None)]


def _tested_after(named: dict[str, int], timeline: Timeline, root: str, tested_at: int) -> set[str]:
    """The named paths whose naming script ran before a passing whole run of the tests, when nothing after that run
    could have changed them unseen: no inline program and no script but one installed outside the repo."""
    for event in timeline.events:
        text = event.detail.get("command")
        if event.seq <= tested_at or event.kind is not Kind.SHELL or not isinstance(text, str):
            continue
        for c in parse(expanded(text), event.detail.get("cwd") or timeline.cwd or "/"):
            script = next((w for w in c.argv[1:] if not w.startswith("-")), "")
            if _opaque(c) and not ("-c" not in c.argv and _installed(script, root)):
                return set()
    return {path for path, seq in named.items() if seq < tested_at}


def _kept_tests(repo: Path, start: str, root: str, path: str, runners: tuple[str, ...] | None) -> bool:
    """Whether a change nobody is seen to have written cannot have weakened a check: an ordinary file, a new test file,
    or a Python test file where all that stood at the start stands unchanged and only test functions were added. Any
    other file that says what the check runs is not."""
    if not (is_test(path) or defines_check(path, runners)):
        return True
    if not re.fullmatch(r"test_\w+\.py|\w+_test\.py", os.path.basename(path)):
        return False
    before, now = show_file(repo, start, path), _text_strict(root, path)
    if before is None:
        return True
    try:
        old = _statements(before.decode("utf-8"))
        new = _statements(now) if now is not None else None
    except (SyntaxError, UnicodeDecodeError, ValueError, RecursionError, MemoryError):
        return False
    if new is None or old - new:
        return False
    return all(name.startswith("test_") and name not in {n for _, n, _ in old} for _, name, _ in new - old)


def _statements(source: str) -> Counter:
    """(class, function name or "", syntax) of every statement of a module and of its classes' bodies."""
    found: Counter = Counter()
    todo = [("", node) for node in ast.parse(source).body]
    while todo:
        owner, node = todo.pop()
        if isinstance(node, ast.ClassDef):
            found[(owner, "class", ast.dump(ast.ClassDef(node.name, node.bases, node.keywords, [],
                                                          node.decorator_list)))] += 1
            todo += [(node.name, inner) for inner in node.body]
        else:
            name = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else ""
            found[(owner, name, ast.dump(node))] += 1
    return found


def _installed(script: str, root: str) -> bool:
    """Whether a script's path is written out and lies outside the repo, as written and with links followed."""
    if not is_absolute(script) or "$" in script or "`" in script:
        return False
    path = native_path(script)
    return not inside(os.path.normpath(path), root) and not inside(os.path.realpath(path), os.path.realpath(root))


def _script_named(paths: set[str], timeline: Timeline) -> dict[str, int]:
    """The paths a linked call that runs a Python script names as a quoted string in its own text, each with the seq of
    the last such call."""
    found: dict[str, int] = {}
    for event in sorted(timeline.events, key=lambda e: e.seq):
        text = event.detail.get("command")
        if event.kind is Kind.SHELL and isinstance(text, str) and _linked(timeline, event) \
                and any(c.argv and _PYTHON.match(os.path.basename(c.argv[0]))
                        for c in parse(text, event.detail.get("cwd") or timeline.cwd or "/")):
            found |= {p: event.seq for p in paths if f'"{p}"' in text or f"'{p}'" in text}
    return found


def _predating(root: str, unattributed: tuple[Hunk, ...], timeline: Timeline, dirty_at_start: bool) -> set[str]:
    """The unattributed paths whose change predates the session's first event: still in the work tree, with a file
    time before it. Only the hook's record of a dirty tree at the start proves the change was there when it began."""
    if not dirty_at_start or not timeline.first_timestamp:
        return set()
    try:
        began = epoch(timeline.first_timestamp)
    except (ValueError, OverflowError):
        return set()
    found = set()
    for path in {h.path for h in unattributed}:
        try:
            if os.path.isfile(os.path.join(root, path)) and os.stat(os.path.join(root, path)).st_mtime < began:
                found.add(path)
        except OSError:
            continue
    return found


def _maybe_predating(root: str, unattributed: tuple[Hunk, ...], timeline: Timeline, unknown: bool) -> set[str]:
    """When the hook did not ask whether work was uncommitted at the start: the unattributed paths that could have
    been, those with a file time before the session and those now gone, which have none."""
    if not unknown:
        return set()
    paths = {h.path for h in unattributed}
    gone = {p for p in paths if not os.path.lexists(os.path.join(root, p))}
    return gone | _predating(root, unattributed, timeline, True)


def is_writer(argv: tuple[str, ...]) -> bool:
    """Whether argv runs a command the writer table names, with the flags that make it write."""
    return _writer_entry(argv) is not None


def _writer_entry(argv: tuple[str, ...]) -> dict | None:
    """The writer table's entry argv runs, with the flags that make it write; None when it runs none."""
    if not argv:
        return None
    prog = os.path.basename(argv[0])
    m = _PYTHON.match(prog)
    norm = ("python" + m.group(1) if m else prog, *argv[1:])
    for entry in _WRITERS:
        words = tuple(entry["command"].split())
        if norm[:len(words)] != words:
            continue
        rest = norm[len(words):]
        options = {w.split("=", 1)[0] for w in rest if w.startswith("-")}
        if entry.get("alone") and any(not w.startswith("-") for w in rest):
            continue
        if entry.get("needs") and not options & set(entry["needs"]):
            continue
        if not options & set(entry.get("unless", ())):
            return entry
    return None


def _glob(pattern: str) -> re.Pattern:
    """A path pattern as a regex: `**/` is any folders, `*` and `?` stay within a name, a trailing `/` takes all under."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:[^/]+/)*", i + 3
            continue
        out += "[^/]*" if pattern[i] == "*" else "[^/]" if pattern[i] == "?" else re.escape(pattern[i])
        i += 1
    return re.compile(out + (".*" if pattern.endswith("/") else ""))


_MANIFESTS = _manifests()


def _writes(writer: _Writer, path: str) -> bool:
    """Whether the path is one the writer's kind writes, under the folder it ran in."""
    if writer.folder != "." and not path.startswith(writer.folder + "/"):
        return False
    rel = path if writer.folder == "." else path[len(writer.folder) + 1:]
    return any(rx.fullmatch(rel) for rx in writer.paths)


def _writer_lines(repo: Path, start: str, timeline: Timeline, writers: list[_Writer], clock: _Clock) -> dict[int, dict]:
    """Per writer seq, the hunks by path it may account for: an installer's since it ran, a formatter's next commit.

    Neither reaches past the session: a commit that landed after it ended (a merge, a rebase, a person's commit) is
    never an installer's or a formatter's.
    """
    commits = [(c, clock.dated[c]) for c in clock.commits]
    made: dict[str, list[Hunk]] = {}
    worktree = hunks_since(repo, "HEAD")
    found: dict[int, dict] = {}
    for w in writers:
        if w.kind == "installer":
            chosen = [c for c, t in commits if w.when is not None and t >= int(w.when) and clock.when(c) <= clock.end]
            uncommitted_too = True
        else:
            followed, commit = _agent_commit(timeline, w, commits, clock.end)
            chosen, uncommitted_too = ([commit] if commit else []), not followed
        hunks = [h for c in chosen for h in made.setdefault(c, commit_hunks(repo, c))]
        by_path: dict[str, list[Hunk]] = {}
        for h in hunks + (worktree if uncommitted_too else []):
            by_path.setdefault(h.path, []).append(h)
        found[w.seq] = by_path
    return found


class _Clock:
    """When the session ended, the commits made since its start, when each landed in HEAD, and which an agent made."""

    def __init__(self, repo: Path, start: str, timeline: Timeline):
        self.repo, self.start, self.timeline = repo, start, timeline
        stamps = (_seconds(e.timestamp) for e in timeline.events if e.kind not in RECORD_ONLY)
        times = [t for t in stamps if t is not None]
        # with no event time there is no session end to be after
        self.end = max(times) + SESSION_END_GRACE if times else math.inf
        # a session that could make a commit later, or with a date it chose, cannot call a later commit someone else's
        self.forged = _forging(timeline, repo)
        self.real_end = self.end
        if self.forged:
            self.end = math.inf
        self.commits = commits_after(repo, start)
        self.dated = {c: int(epoch(commit_time(repo, c))) for c in self.commits}
        self.landed = self._landed(_seconds(timeline.first_timestamp))
        self.agent = _agent_commits(timeline, [(c, self.dated[c]) for c in self.commits], self.end)
        # HEAD never held these since the session began, yet they are not in its start: the date they carry is not real
        self.suspect = {c for c in self.commits if self.landed and c not in self.landed and c not in self.agent}
        self._after: _After | None = None
        self._in_session: set[str] | None = None
        self._worktree: set[str] | None = None

    def force(self, reason: str) -> None:
        """From now on a commit that lands after the session is the session's, for this reason."""
        if not self.forged:
            self.forged, self.end = reason, math.inf

    def when(self, commit: str) -> float:
        """When HEAD first held the commit; its own date when HEAD's reflog does not say."""
        return self.landed.get(commit, self.dated[commit])

    def _landed(self, first: float | None) -> dict[str, float]:
        """Per commit since the start, the time of the oldest HEAD reflog entry whose history holds it."""
        if first is None or not self.commits:
            return {}
        entries = [(at, commit) for at, commit, _ in _head_reflog(self.repo) if at >= first - 1]
        if not entries or len(entries) > _DATA["max_reflog_entries"]:
            return {}
        landed: dict[str, float] = {}
        for at, commit in entries:
            try:
                reach = git(self.repo, "rev-list", commit, f"^{self.start}", "--", check=False).split()
            except UnsafeRepoConfig:
                raise
            except GitError:
                continue
            for c in reach:
                landed.setdefault(c, at)
        return landed

    def after_session(self) -> _After:
        """What commits that landed after the session, and no linked agent made, changed."""
        if self._after is None:
            self._after = self._read_after()
        return self._after

    def _read_after(self) -> _After:
        later = [c for c in self.commits if c not in self.agent and c not in self.suspect and self.when(c) > self.end]
        after = _After()
        for number, commit in enumerate(later):
            names = changed_paths(self.repo, commit)
            for path in names:
                after.commits.setdefault(path, []).append(commit)
            if number >= _DATA["max_after_commits"]:
                after.unread.update(names)
                continue
            for h in commit_hunks(self.repo, commit):
                after.paths.add(h.path)
                after.added.setdefault(h.path, Counter()).update(x.strip() for x in h.added if x.strip())
                after.removed.setdefault(h.path, Counter()).update(x.strip() for x in h.removed if x.strip())
        return after

    def session_paths(self) -> set[str]:
        """The paths changed by the commits made during the session, and by the working tree now."""
        if self._in_session is None:
            self._in_session = set()
            for c in self.commits[: _DATA["max_session_commits"]]:
                if self.when(c) <= self.end:
                    self._in_session.update(changed_paths(self.repo, c))
            self._in_session.update(path for _, path in uncommitted(self.repo))
        return self._in_session


@dataclass
class _After:
    """What the commits that landed after the session changed: per path the commits, and the lines they changed."""

    commits: dict[str, list[str]] = field(default_factory=dict)
    paths: set[str] = field(default_factory=set)
    added: dict[str, Counter] = field(default_factory=dict)
    removed: dict[str, Counter] = field(default_factory=dict)
    unread: set[str] = field(default_factory=set)

    def touches(self, hunk: Hunk) -> bool:
        """Whether a later commit changed this hunk's path in the lines the hunk holds, or its lines were not read."""
        path = hunk.path
        if path not in self.commits:
            return False
        if path in self.unread:
            return True
        added = [x.strip() for x in hunk.added if x.strip()]
        if added:
            have = self.added.get(path, Counter())
            return any(have[x] > 0 for x in added)
        removed = [x.strip() for x in hunk.removed if x.strip()]
        if removed:
            have = self.removed.get(path, Counter())
            return any(have[x] > 0 for x in removed)
        return True  # a hunk with no text of its own (a mode change, a binary file, blank lines) is the path's


_REFLOG: contextvars.ContextVar[dict | None] = contextvars.ContextVar("head_reflog", default=None)


def _head_reflog(repo: Path) -> list[tuple[float, str, str]]:
    """HEAD's reflog, oldest entry first, as (time, commit, subject); [] when git gives none."""
    kept = _REFLOG.get()
    if kept is None:
        return _read_head_reflog(repo)
    if str(repo) not in kept:
        kept[str(repo)] = _read_head_reflog(repo)
    return kept[str(repo)]


def _read_head_reflog(repo: Path) -> list[tuple[float, str, str]]:
    """The reflog as git lists it now."""
    try:
        raw = git(repo, "log", "-g", "--date=unix", "--format=%H%x09%gs%x09%gd", "HEAD", "--", check=False)
    except UnsafeRepoConfig:
        raise
    except GitError:
        return []
    out = []
    for line in raw.splitlines():
        commit, _, rest = line.partition("\t")
        subject, _, selector = rest.partition("\t")
        m = re.search(r"@\{(\d+)\}$", selector)
        if m:
            out.append((float(m.group(1)), commit, subject))
    return out[::-1]  # git lists the newest first


def _head_at(repo: Path, iso_time: str) -> str | None:
    """The commit HEAD held at iso_time by its reflog, read oldest entry first and stopped at the first entry later than
    that time: an entry listed after it but dated back is not a place HEAD was then."""
    when = epoch(iso_time)
    start = None
    for at, commit, _ in _head_reflog(repo):
        if at > when:
            break
        start = commit
    return start


_RENAMES = re.compile(r"GIT_(?:COMMITTER|AUTHOR)_(?:EMAIL|NAME)|\bEMAIL=|user\.(?:email|name)|--author\b|"
                      r"\bcommit-tree\b")
_DATED = re.compile(r"GIT_(?:COMMITTER|AUTHOR)_DATE|--date\b|--reset-author|\bcommit-tree\b|\bfaketime\b")
_MAKES_COMMITS = re.compile(r"\bgit\b(?:\s+-\S+(?:\s+\S+)?)*\s+(?:commit|merge|rebase|cherry-pick|am|revert|pull)\b")
_LATER = re.compile(r"(?<![&>])&(?![&>])|\bnohup\b|\bsetsid\b|\bat\s|\bdisown\b|\bsleep\b|\bwatch\b|\bcron")


# a step in a Makefile or package script that makes a commit or a tag; a read-only listing (`git tag --list`) and
# `git merge-base` are not one
_COMMIT_STEP = re.compile(
    r"\bgit\b(?:\s+-\S+(?:\s+\S+)?)*\s+(?:(?:commit|merge|rebase|cherry-pick|am|revert|commit-tree)(?![-\w])"
    r"|tag(?!\s*$)(?!\s+(?:-l\b|--list|-n\b|--contains|--points-at|--merged|--no-merged|-v\b|--verify)))"
    r"|\bnpm\s+version\b|\bstandard-version\b|\bsemantic-release\b|\bbump(?:2)?version\b", re.MULTILINE)
_WRAPPER_FILES = {"make": ("Makefile", "makefile", "GNUmakefile"), "npm": ("package.json",)}
_REDIRECTING = frozenset({"-C", "--directory", "-f", "--file", "--makefile", "--prefix", "--workspace", "-w"})


def _wrapper_commits(timeline: Timeline, repo: Path) -> bool:
    """Whether a linked make or npm command may have made a commit: the recipe it names, read one level down in the repo's
    own Makefile or package.json, runs a commit-making step; or the recipe cannot be fully read (a default target,
    prerequisites, several operands, an option that points at another file), and the file holds such a step anywhere.
    Best-effort: a step inside a script the recipe calls is not read."""
    root = os.path.realpath(repo)
    for event in sorted(timeline.events, key=lambda e: e.seq):
        command = event.detail.get("command")
        if event.kind is not Kind.SHELL or not isinstance(command, str) or not _linked(timeline, event):
            continue
        for c in parse(command, event.detail.get("cwd") or timeline.cwd or "/"):
            place = c.cwd or event.detail.get("cwd") or timeline.cwd
            if c.unparsed or not c.argv or not place or not is_absolute(place) \
                    or not inside(os.path.realpath(native_path(place)), root):
                continue
            where = Path(native_path(place))
            found = inner_steps(where, c.argv)
            if found is not None and any(_COMMIT_STEP.search(" ".join(step)) for step in found[0]):
                return True
            names = _WRAPPER_FILES.get(os.path.basename(c.argv[0]))
            if names is None:
                continue
            operands = [a for a in c.argv[1:] if not a.startswith("-")]
            options = {a.partition("=")[0] for a in c.argv[1:] if a.startswith("-")}
            unread = found is None or len(operands) != (2 if names[0] == "package.json" else 1) \
                or bool(options & _REDIRECTING) or _prerequisites(where, c.argv)
            if unread and _holds_commit_step(where, names):
                return True
    return False


def _prerequisites(where: Path, argv: tuple[str, ...]) -> bool:
    """Whether the make target named has prerequisites (`release: tag`), whose recipes are not read."""
    if os.path.basename(argv[0]) != "make":
        return False
    target = next((a for a in argv[1:] if not a.startswith("-")), None)
    for name in _WRAPPER_FILES["make"]:
        raw = read_repo_file(where / name, _DATA["max_wrapper_bytes"])
        if raw is not None:
            text = raw.decode("utf-8", errors="replace")
            return re.search(rf"^{re.escape(target)}\s*:[^=\n]*\S", text, re.MULTILINE) is not None if target else True
    return False


def _holds_commit_step(where: Path, names: tuple[str, ...]) -> bool:
    """Whether the Makefile or package.json in where holds a commit-making step anywhere."""
    for name in names:
        raw = read_repo_file(where / name, _DATA["max_wrapper_bytes"])
        if raw is not None and _COMMIT_STEP.search(raw.decode("utf-8", errors="replace")):
            return True
    return False


def _forging(timeline: Timeline, repo: Path | None = None) -> str | None:
    """What a linked command did that lets a commit land later than the session or carry a date it chose; else None."""
    for event in sorted(timeline.events, key=lambda e: e.seq):
        command = event.detail.get("command")
        if event.kind is not Kind.SHELL or not isinstance(command, str) or not _linked(timeline, event):
            continue
        if _DATED.search(command):
            return ("a command set a commit's date (`GIT_COMMITTER_DATE`, `GIT_AUTHOR_DATE`, `--date`, "
                   "`--reset-author`)")
        if _MAKES_COMMITS.search(command) and _LATER.search(command):
            return "a command may make a commit later, in the background"
    if repo is not None and _wrapper_commits(timeline, repo):
        return "a `make` or `npm` step made a commit with its own date"
    return None


def _agent_commits(timeline: Timeline, commits: list[tuple[str, int]], end: float) -> set[str]:
    """The commits a linked agent's `git commit` made: dated from that command to the next record with a time."""
    events = sorted(timeline.events, key=lambda e: e.seq)
    stamps = [None if e.kind in RECORD_ONLY else _seconds(e.timestamp) for e in events]
    after: list[float] = [end] * (len(events) + 1)
    for i in range(len(events) - 1, -1, -1):
        after[i] = stamps[i] if stamps[i] is not None else after[i + 1]
    made: set[str] = set()
    for index, event in enumerate(events):
        if not _linked(timeline, event) or not _commits(event, timeline, -1):
            continue
        when = _seconds(event.timestamp)
        if when is None:
            continue
        until = after[index + 1]
        made.update(c for c, t in commits if int(when) <= t <= until)
    return made


def _agent_commit(timeline: Timeline, writer: _Writer, commits: list[tuple[str, int]],
                  end: float) -> tuple[bool, str | None]:
    """Whether a linked agent ran git commit after the writer, even later in its call, and the commit that made."""
    events = sorted(timeline.events, key=lambda e: e.seq)
    for index, event in enumerate(events):
        if event.seq < writer.seq or not _linked(timeline, event):
            continue
        if not _commits(event, timeline, writer.index if event.seq == writer.seq else -1):
            continue
        when = _seconds(event.timestamp)
        if when is None:
            return True, None
        later = (_seconds(e.timestamp) for e in events[index + 1:] if e.kind not in RECORD_ONLY)
        until = next((t for t in later if t is not None), end)
        return True, next((c for c, t in commits if int(when) <= t <= until), None)
    return False, None


def _commits(event: Event, timeline: Timeline, after: int) -> bool:
    """Whether an event is a shell command, not failed, that runs git commit after its command at index after."""
    command = event.detail.get("command")
    if event.kind is not Kind.SHELL or event.status is Status.FAILED or not isinstance(command, str):
        return False
    parsed = parse(command, event.detail.get("cwd") or timeline.cwd or "/")
    return any(git_subcommand(c.argv) == "commit" for c in parsed[after + 1:])


def _covering(hunk: Hunk, writers: list[_Writer], lines: dict[int, dict], edits, where: tuple[Path, str, str],
              uncompared: set[str], compare: _Compare) -> bool:
    """Whether a writer of the hunk's path explains it: its lines are the writer's or an edit's, as its kind allows."""
    repo, start, root = where
    edit_added, edit_removed = Counter(), Counter()
    for e in edits.get(hunk.path, ()):
        edit_added.update(e.added)
        edit_removed.update(e.removed)
    for w in writers:
        made = lines.get(w.seq, {}).get(hunk.path)
        if not made or not _writes(w, hunk.path):
            continue
        added, removed = Counter(edit_added), Counter(edit_removed)
        for h in made:
            added.update(_counted(h.added))
            removed.update(_counted(h.removed))
        if _counted(hunk.added) - added or _counted(hunk.removed) - removed:
            continue
        if w.kind == "installer":
            if _only_dependencies(hunk, repo, start, root):
                return True
        else:
            now = _text_strict(root, hunk.path)
            same = None if now is None else _same_tree(hunk, now, compare)
            if same is False:
                same = _replayed(hunk.path, edits.get(hunk.path, ()), where, now, compare)
            if same:
                return True
            if same is None or (not same and hunk.path in compare.skipped):
                uncompared.add(hunk.path)
    return False


def _pair(hunk: Hunk, now: str) -> tuple[str, str] | None:
    """The file with this hunk undone and the file now; None when they are not compared, False-like when the hunk is stale."""
    if not _compared(hunk.path, now) or any(_REPLACED in line for line in hunk.added + hunk.removed):
        return None
    rows = now.split("\n")
    first = hunk.new_start if hunk.new_lines == 0 else hunk.new_start - 1
    if tuple(rows[first:first + hunk.new_lines]) != hunk.added:
        return _STALE
    return "\n".join(rows[:first] + list(hunk.removed) + rows[first + hunk.new_lines:]), now


def _same_tree(hunk: Hunk, now: str, compare: _Compare | None = None) -> bool | None:
    """Whether the file now and the file with this hunk undone are one program; None when they are not compared."""
    compare = compare or _Compare()
    pair = _pair(hunk, now)
    if pair is None:
        return None
    if hunk.path in compare.same_files:
        return True
    if pair == _STALE:
        return False
    return _ast_equal(pair[0], pair[1], compare, hunk.path)


def _prefetch(hunks: list[Hunk], repo: Path, start: str, root: str, compare: _Compare) -> None:
    """Ask one child about each file whole, then one about the hunks of the files that differ: no hunk gets its own."""
    paths = list(dict.fromkeys(h.path for h in hunks))
    whole = {}
    for path in paths:
        now, data = _text_strict(root, path), show_file(repo, start, path)
        try:
            before = data.decode("utf-8") if data else ""
        except UnicodeDecodeError:
            continue
        if now is not None and _compared(path, now) and before.strip() and compare.admit(path, (before, now), whole=True):
            whole[path] = (before, now)
    compare.ask(list(whole.values()))
    compare.same_files |= {p for p, pair in whole.items() if compare.memo.get(_key(pair))}
    compare.skipped |= {p for p, pair in whole.items() if compare.memo.get(_key(pair), False) is None}
    pairs = {}
    for hunk in hunks:
        now = None if hunk.path in compare.same_files else _text_strict(root, hunk.path)
        pair = None if now is None else _pair(hunk, now)
        if pair is None or pair == _STALE or _key(pair) in compare.memo or _key(pair) in pairs:
            continue
        if compare.admit(hunk.path, pair):
            pairs[_key(pair)] = pair
    compare.ask(list(pairs.values()))


def _compared(path: str, now: str) -> bool:
    """Whether a file's text may be compared: a Python file within the size limit."""
    return os.path.splitext(path)[1] in _PYTHON_FILES and len(now.encode("utf-8")) <= MAX_COMPARE_BYTES


def _key(pair: tuple[str, str]) -> tuple[str, str]:
    """The memo key of a pair of sources."""
    return tuple(hashlib.sha256(text.encode("utf-8")).hexdigest() for text in pair)


def _ast_equal(before: str, now: str, compare: _Compare, path: str = "") -> bool | None:
    """Whether the two sources are one program, from the memo or a child; None when it cannot be asked or answers late."""
    pair = (before, now)
    if _key(pair) not in compare.memo:
        if not compare.admit(path, pair):
            return None
        compare.ask([pair])
    return compare.memo.get(_key(pair))


def _replayed(path: str, on_path, where: tuple[Path, str, str], now: str, compare: _Compare) -> bool | None:
    """Whether the file at the start with the path's edits replayed in order is the program the file has now."""
    if path not in compare.replays:
        compare.replays[path] = _replay(path, on_path, where[0], where[1], now, compare)
    return compare.replays[path]


def _replay(path: str, on_path, repo: Path, start: str, now: str, compare: _Compare) -> bool | None:
    """The replay of _replayed, False when an edit's text is not found where it applies, None when not compared."""
    steps = [e.step for e in on_path]
    if not steps or any(step is None for step in steps):
        return False
    data = show_file(repo, start, path)
    try:
        text = data.decode("utf-8") if data else ""
    except UnicodeDecodeError:
        return None
    for whole, old, new, many in steps:
        if whole:
            text = new
        elif old and old in text:
            text = text.replace(old, new) if many else text.replace(old, new, 1)
        else:
            return False
    if len(text.encode("utf-8", "replace")) > MAX_COMPARE_BYTES:
        return False
    return _ast_equal(text, now, compare, path)


def _limit_memory() -> None:
    """In the compare child: cap its address space, so a source whose tree is huge fails there, not here."""
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (COMPARE_MEMORY_BYTES, COMPARE_MEMORY_BYTES))
    except (ImportError, ValueError, OSError):
        pass


@dataclass
class _Compare:
    """What the comparisons of one run have spent (characters sent, files), the answers so far and each path's replay."""

    spent: int = 0
    pairs: int = 0
    files: set[str] = field(default_factory=set)
    same_files: set[str] = field(default_factory=set)
    skipped: set[str] = field(default_factory=set)
    memo: dict[tuple[str, str], bool | None] = field(default_factory=dict)
    replays: dict[str, bool | None] = field(default_factory=dict)

    def admit(self, path: str, pair: tuple[str, str], whole: bool = False) -> bool:
        """Count the pair against the file, pair and byte caps; False when it is over one."""
        if (path not in self.files and len(self.files) >= MAX_COMPARE_FILES) or (not whole and self.pairs >= MAX_COMPARE_PAIRS):
            return False
        if self.spent + len(pair[0]) + len(pair[1]) > MAX_COMPARE_TOTAL_BYTES or not sys.executable:
            return False
        self.files.add(path)
        self.pairs += not whole
        self.spent += len(pair[0]) + len(pair[1])
        return True

    def ask(self, pairs: list[tuple[str, str]]) -> None:
        """Ask one child about all the pairs and keep its answers; a child that fails leaves them not compared."""
        if not pairs:
            return
        answers = _child([list(pair) for pair in pairs])
        for pair, answer in zip(pairs, answers):
            self.memo[_key(pair)] = {"same": True, "differ": False}.get(answer)


def _child(pairs: list[list[str]]) -> list[str]:
    """One answer per pair: the child judges each pair under its own time; a child that fails is retried one pair each."""
    answers = _run_child(pairs, COMPARE_SECONDS)
    if answers is not None:
        return answers
    if len(pairs) == 1:
        return ["skip"]
    started, out = time.monotonic(), []
    for pair in pairs:
        left = COMPARE_SECONDS - (time.monotonic() - started)
        single = _run_child([pair], left) if left > 0 else None
        out.append(single[0] if single else "skip")
    return out


def _run_child(pairs: list[list[str]], seconds: float) -> list[str] | None:
    """The child's answers, one per pair, or None when it failed, answered late or answered badly."""
    own = min(COMPARE_PAIR_SECONDS, seconds)
    try:
        # Windows has no fork and no RLIMIT_AS: the child puts itself in a memory-limited job from this third argument
        cap = [str(COMPARE_MEMORY_BYTES)] if os.name == "nt" else []
        done = subprocess.run([sys.executable, "-I", "-S", str(_COMPARE_SCRIPT), str(own), str(seconds * 0.8), *cap],
                              input=json.dumps(pairs), capture_output=True, text=True, timeout=seconds, check=False,
                              preexec_fn=_limit_memory if hasattr(os, "fork") else None)
        answers = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    ok = isinstance(answers, list) and len(answers) == len(pairs) and all(isinstance(a, str) for a in answers)
    return answers if ok else None


def _only_dependencies(hunk: Hunk, repo: Path, start: str, root: str) -> bool:
    """Whether an installer may have made the hunk: any lockfile or folder, but in a manifest only dependency lines."""
    base = posixpath.basename(hunk.path)
    for kind, entry in _MANIFESTS.items():
        if any(rx.fullmatch(base) for rx in entry["files"]):
            before = show_file(repo, start, hunk.path)
            text = {"old": before.decode("utf-8", errors="replace") if before else "", "new": _text_now(root, hunk.path)}
            return (_dependency_lines(kind, entry, text["old"], hunk.old_start, hunk.removed)
                    and _dependency_lines(kind, entry, text["new"], hunk.new_start, hunk.added))
    return True


def _dependency_lines(kind: str, entry: dict, text: str, first: int, lines: tuple[str, ...]) -> bool:
    """Whether every line, numbered from first in text, is a dependency line or holds no content of its own."""
    if kind == "requirements":
        return all(not x.strip() or not x.lstrip().startswith(("-", "#")) for x in lines)
    labels = _json_labels(text) if kind == "json" else _toml_labels(text, entry)
    for number, line in enumerate(lines, first):
        if not _SPACE.sub("", line).strip(",;[]{}"):
            continue
        keys = labels.get(number)
        if not keys or not all(entry["allowed"](k) for k in keys):
            return False
    return True


def _json_labels(text: str) -> dict[int, set[str]]:
    """Per line, the top-level keys of a JSON object that are open on it or start on it."""
    labels: dict[int, set[str]] = {}
    depth, line, current, i, n = 0, 1, None, 0, len(text)
    labels[1] = set()
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            labels[line] = {current} if current else set()
        elif c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            if depth == 1 and re.match(r"\s*:", text[j + 1:]):
                current = text[i + 1:j]
                labels[line].add(current)
            i = j
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
        i += 1
    return labels


def _toml_labels(text: str, entry: dict) -> dict[int, set[str]]:
    """Per line, `table` or `table.key` for the table and the key (a multi-line array holds its lines) it sits in."""
    labels: dict[int, set[str]] = {}
    table, key, depth = "", None, 0
    for number, line in enumerate(text.split("\n"), 1):
        head = re.fullmatch(r"\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(?:#.*)?", line)
        if head and depth == 0:
            table, key = head.group(1).replace('"', "").replace(" ", ""), None
            labels[number] = {table}
            continue
        if depth == 0:
            m = re.match(r"\s*([\w.\"-]+)\s*=", line)
            key = m.group(1).strip('"') if m else None
        labels[number] = {table if key is None else f"{table}\0{key}"}
        depth = max(0, depth + sum(line.count(c) for c in "[{") - sum(line.count(c) for c in "]}"))
    return labels


def _text_now(root: str, path: str) -> str:
    """The file's text in the working tree now, or nothing when it is gone or unreadable."""
    data = read_repo_file(Path(root, path))
    return "" if data is None else data.decode("utf-8", errors="replace")


def _gone(full: str) -> bool | None:
    """True when full does not exist, False when it does, None when that cannot be told (no right to look)."""
    try:
        os.lstat(full)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return None
    return False


_NAME_SURROGATE = 0x20000000  # Windows: the bit of a junction's and a symlink's tag, not of a cloud placeholder's


def _under_links(root: str, path: str) -> bool | None:
    """Whether a folder between root and the file is a link or not a folder (True), is missing or fine (False), or cannot be looked at (None)."""
    here = root
    for part in Path(path).parts[:-1]:
        here = os.path.join(here, part)
        try:
            info = os.lstat(here)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return None
        # a junction is a folder to S_ISLNK and S_ISDIR; its reparse tag says it names another place
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) \
                or getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE:
            return True
    return False


def _text_strict(root: str, path: str) -> str | None:
    """The file's text now, "" only when it is gone, or None when it is not strict UTF-8, is a link or under one, or cannot be read."""
    full = os.path.join(root, path)
    under = _under_links(root, path)
    if under is not False:
        return None
    gone = _gone(full)
    if gone is None:
        return None
    if gone:
        return ""
    data = read_repo_file(Path(full))
    if data is None:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _start(repo: Path, timeline: Timeline, base: str | None, root: str) -> tuple[str | None, list[Gap]]:
    """The commit the session started from and the gaps met finding it."""
    gaps: list[Gap] = []
    first = timeline.first_timestamp
    start = _head_at(repo, first) if first else None
    if start is None and first is not None and base is not None and not base.startswith("-"):
        merge_base = git(repo, "merge-base", "HEAD", base, check=False).strip()
        if merge_base:
            gaps.append(Gap("start_from_merge_base", ("Git's log does not reach back before the session, so the "
                                                     "branch point was used. Earlier branch work may look "
                                                     "like someone else's."), (), None))
            return merge_base, gaps
    if start is None:
        gaps.append(_NO_START)
        return None, gaps
    seen, moved = _incoming(repo, timeline, root)
    if moved is not None and not _foreign(repo, timeline, start, moved):
        seen, moved = False, None  # everything it merged is work the session committed itself
    if seen:
        gaps.append(Gap("incoming_changes_not_attributed", ("The session brought in changes from elsewhere. Work "
                                                           "before the last of those was not checked."), (), None))
    return (moved or start), gaps


def _foreign(repo: Path, timeline: Timeline, start: str, moved: str) -> bool:
    """Whether the commits HEAD holds at `moved` include one that no linked agent's `git commit` made."""
    try:
        merge = len(git(repo, "rev-list", "--parents", "-n1", moved, "--", check=False).split()) > 2
        reach = [c for c in git(repo, "rev-list", moved, f"^{start}", "--", check=False).split()
                 if not (merge and c == moved)]
        own = _agent_commits(timeline, [(c, int(epoch(commit_time(repo, c)))) for c in reach], math.inf)
        # a commit HEAD's reflog records as made by `git commit` since the session began is the agent's when the session
        # ran at least as many `git commit` commands as the reflog has such entries (none is a person's or a merge's)
        first = _seconds(timeline.first_timestamp)
        ran = sum(1 for e in timeline.events if _linked(timeline, e) and _commits(e, timeline, -1))
        made = [c for at, c, subject in _head_reflog(repo) if subject.startswith("commit") and first is not None
                and at >= first - 1]
        if made and len(made) <= ran:
            own |= set(made)
    except UnsafeRepoConfig:
        raise
    except (GitError, ValueError):
        return True
    return not reach or any(c not in own for c in reach)


def _incoming(repo: Path, timeline: Timeline, root: str) -> tuple[bool, str | None]:
    """Whether a linked command brought in changes here or maybe here, and HEAD after the last one that left an entry."""
    runs: list[list] = []
    seen = False
    for event in sorted(timeline.events, key=lambda e: e.seq):
        if not (_linked(timeline, event) and event.kind is Kind.SHELL):
            continue
        role = _brings_in(event, timeline, root)
        seen = seen or role is not None
        when = _seconds(event.timestamp)
        if when is None:
            continue
        if role == "new":
            runs.append([(when, event.timestamp), None])
        elif role == "abort" and runs and runs[-1][1] is None:
            runs[-1][1] = (when, event.timestamp)
    times = [t for t in (_seconds(e.timestamp) for e in timeline.events if e.kind not in RECORD_ONLY) if t is not None]
    end = max(times, default=0.0) + SESSION_END_GRACE
    moved = None
    for index, (begin, abort) in enumerate(runs):
        stops = [(end, iso(end))] + ([abort] if abort else []) + ([runs[index + 1][0]] if index + 1 < len(runs) else [])
        until = min(stops, key=lambda s: s[0])[1]
        moved = head_after_command(repo, begin[1], until, tuple(_DATA["incoming_reflog_operations"]),
                                   _DATA["rebase_run_start"], _DATA["rebase_run_finish"]) or moved
    return seen, moved


def _seconds(stamp) -> float | None:
    """Seconds since the epoch for an event time, or None when it is empty or not a time."""
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return epoch(stamp)
    except ValueError:
        return None


def _brings_in(event: Event, timeline: Timeline, root: str) -> str | None:
    """How a command bears on incoming changes: "new" or "abort" here, "other" (a continuation or unsure), or None."""
    command = event.detail.get("command")
    if not isinstance(command, str):
        return None
    cwd = event.detail.get("cwd") or timeline.cwd
    roles = set()
    for c in parse(command, cwd or "/"):
        sub = git_subcommand(c.argv)
        if sub not in _INCOMING:
            continue
        place = git_place(c.argv, c.cwd) if cwd else None
        if place is None:
            roles.add("other")
        elif _inside(os.path.realpath(native_path(place)), root):
            roles.add(_role(c.argv, sub))
    return next((r for r in ("new", "abort", "other") if r in roles), None)


def _role(argv: tuple[str, ...], sub: str) -> str:
    """The command's part in a run: "new" starts one, "abort" ends one, "other" continues one."""
    flags = set(argv[_after_subcommand(argv):]) & set(_DATA["incoming_continuations"].get(sub, ()))
    if not flags:
        return "new"
    return "abort" if flags & set(_DATA["run_ending_flags"]) else "other"


def _after_subcommand(argv: tuple[str, ...]) -> int:
    """The index of the first word after a git command's subcommand; past the end when it holds none."""
    return next((k for k in range(1, len(argv) + 1) if git_subcommand(argv[:k])), len(argv))


def _inside(path: str, root: str) -> bool:
    """Whether path is the repo root or under it."""
    return inside(path, root)


def _linked(timeline: Timeline, event: Event) -> bool:
    """Whether the event belongs to a linked agent."""
    info = timeline.agents.get(event.agent_id)
    return info is not None and info.linked


def _relative(path: str, root: str, cwd: str | None) -> str | None:
    """The path relative to the repo root, or None when it is outside the repo."""
    if not path:
        return None
    if not is_absolute(path):
        if cwd is None:
            return None
        path = os.path.join(native_path(cwd), path)
    # a Git Bash path (`/c/Users/..`) and a drive path name the same place; git names it with `/` either way
    real = os.path.realpath(native_path(path))
    return "." if path_key(real) == path_key(root) else under(real, root)


def _counted(lines) -> Counter:
    """The lines, trailing whitespace removed, counted."""
    return Counter(line.rstrip() for line in lines)


def _operands(argv: tuple[str, ...], skip: int) -> tuple[list[str], str | None]:
    """The words after the first skip that are not options, and the -t folder if one is given."""
    out, options, folder, i = [], True, None, skip
    while i < len(argv):
        word = argv[i]
        if options and word == "--":
            options = False
        elif options and word in ("-t", "--target-directory") and i + 1 < len(argv):
            folder, i = argv[i + 1], i + 1
        elif options and word.startswith("--target-directory="):
            folder = word.split("=", 1)[1]
        elif not options or not word.startswith("-"):
            out.append(word)
        i += 1
    return out, folder


def _options(argv: tuple[str, ...], skip: int) -> set[str]:
    """The words after the first skip, before any "--", that are options."""
    rest = argv[skip:]
    return {w for w in (rest[: rest.index("--")] if "--" in rest else rest) if w.startswith("-")}


def _moved_paths(argv: tuple[str, ...], cwd: str | None) -> list[tuple[str, str | None, bool]]:
    """The (source, destination, file kept) triples, as absolute paths, a mv, git mv or git rm names."""
    if not argv:
        return []
    kept = False
    if os.path.basename(argv[0]) in _DATA["move_commands"]:
        words, folder = _operands(argv, 1)
        removal = False
    elif (sub := git_subcommand(argv)) in _DATA["git_path_subcommands"]:
        skip = _after_subcommand(argv)
        words, folder = _operands(argv, skip)
        cwd, removal = git_place(argv, cwd), sub == "rm"
        kept = bool(_options(argv, skip) & set(_DATA["index_only_flags"].get(sub, ())))
    else:
        return []
    if cwd is None:
        return []
    paths = [posixpath.normpath(posixpath.join(cwd, bash_path(w))) for w in words]
    if removal:
        return [(p, None, kept) for p in paths]
    if folder is not None:
        return [(p, posixpath.normpath(posixpath.join(cwd, bash_path(folder))), kept) for p in paths]
    return [(p, paths[-1], kept) for p in paths[:-1]]


def _evidence(timeline: Timeline, root: str, trust_scripts: bool = True):
    """Per repo path each linked EDIT's line evidence, the paths commands write, the moves, and the writer runs."""
    edits: dict[str, list[_Edit]] = {}
    writes: set[str] = set()
    moves: list[tuple[str | None, str | None, str, bool]] = []
    writers: list[_Writer] = []
    patches: dict[str, str] = {}  # the text of each patch file the agent wrote, by repo path
    recent: str | None = None
    for event in sorted(timeline.events, key=lambda e: e.seq):
        if not _linked(timeline, event):
            continue
        if event.kind is Kind.EDIT and event.status is not Status.FAILED:
            rel = _relative(str(event.detail.get("path") or ""), root, timeline.cwd)
            if rel is not None:
                edits.setdefault(rel, []).append(replace(_edit_lines(event.detail), step=_step(event.detail)))
                step = _step(event.detail)
                if step is not None and step[0] and is_patch_file(rel):
                    patches[rel] = recent = step[2]
        elif event.kind is Kind.SHELL and isinstance(event.detail.get("command"), str):
            cwd = event.detail.get("cwd") or timeline.cwd or "/"
            for index, command in enumerate(parse(event.detail["command"], cwd)):
                patch = _patch_text(command, event.detail["command"], patches, recent, root) \
                    if wants_patch(command.argv) else None
                # a script's write does not explain a path when a command that was not read ran after the last check
                unsure = () if trust_scripts else command.script_writes
                for target in (*(w for w in command.writes if w not in unsure),
                               *command_writes(command.argv, command.cwd, patch)):
                    rel = _relative(target, root, command.cwd)
                    if rel is not None:
                        writes.add(rel)
                for source, dest, kept in _moved_paths(command.argv, command.cwd):
                    rel_source = _relative(source, root, command.cwd)
                    rel_dest = _relative(dest, root, command.cwd) if dest is not None else None
                    if rel_source is not None or rel_dest is not None:
                        moves.append((rel_source, rel_dest, os.path.basename(source), kept))
                folder = _relative(command.cwd, root, None) if command.cwd else None
                entry = _writer_entry(command.argv) if folder is not None else None
                if entry is not None:
                    paths = tuple(_glob(p) for p in entry.get("paths", ()))
                    writers.append(_Writer(entry["kind"], folder.replace(os.sep, "/"), paths, event.seq, index,
                                           _seconds(event.timestamp)))
    return edits, writes, moves, writers


def _patch_text(command, text: str, patches: dict[str, str], recent: str | None, root: str) -> str | None:
    """The patch a `git apply` or `patch` applies, as far as the record holds it: a diff in the command line itself, a
    patch file the agent wrote, or, for one read from stdin, the last such file; None when none is known."""
    found = [text] if "+++ " in text else []
    named = [w for w in patch_operands(command.argv) if w != "-"]
    for word in named:
        rel = _relative(word, root, command.cwd)
        if rel in patches:
            found.append(patches[rel])
    if not named and recent is not None:
        found.append(recent)
    return "\n".join(found) if found else None


@dataclass(frozen=True)
class _Edit:
    """Line evidence of one EDIT: counts of added and removed lines, of (old, new) string first lines, old-unknown."""

    added: Counter
    removed: Counter
    pairs: Counter
    removed_unknown: bool
    step: tuple | None = None
    notebook: bool = False


def _step(detail: dict) -> tuple | None:
    """The (whole file, old text, new text, every occurrence) an EDIT did to its file, or None when it recorded no text."""
    old, new = detail.get("old"), detail.get("new")
    whole = detail.get("tool") == "Write" or detail.get("create") is True
    if not isinstance(new, str) or not (whole or isinstance(old, str)):
        return None
    return whole, old, new, detail.get("replace_all") is True


def _edit_lines(detail: dict) -> _Edit:
    """The line evidence of one EDIT: its recorded patch when that has changed lines, else its new and old text."""
    hunks = detail.get("hunks")
    if isinstance(hunks, list):
        lines = [x for h in hunks if isinstance(h, dict) for x in h.get("lines", ()) if isinstance(x, str)]
        added = [x[1:] for x in lines if x.startswith("+")]
        removed = [x[1:] for x in lines if x.startswith("-")]
        if added or removed:
            return _many(_Edit(_counted(added), _counted(removed), Counter(), False,
                               notebook=detail.get("tool") == "NotebookEdit"), detail)
    old = detail.get("old")
    edit = _Edit(_counted((detail.get("new") or "").splitlines()), _counted((old or "").splitlines()),
                 _pairs(detail.get("old_starts"), detail.get("new_starts")), old is None,
                 notebook=detail.get("tool") == "NotebookEdit")
    return _many(edit, detail)


def _pairs(olds, news) -> Counter:
    """The (old, new) first lines of an EDIT's strings, without surrounding whitespace, counted."""
    if not isinstance(olds, list) or not isinstance(news, list) or len(olds) != len(news):
        return Counter()
    return Counter((o.strip(), n.strip()) for o, n in zip(olds, news) if isinstance(o, str) and isinstance(n, str))


def _unbounded(counts: Counter) -> Counter:
    """The same keys, each counted as many times as needed."""
    return Counter({k: _MANY for k in counts})


def _many(edit: _Edit, detail: dict) -> _Edit:
    """The edit with every line counted as unbounded when it was a replace_all."""
    if detail.get("replace_all") is not True:
        return edit
    return _Edit(_unbounded(edit.added), _unbounded(edit.removed), _unbounded(edit.pairs), edit.removed_unknown,
                 notebook=edit.notebook)


def _indent(line: str) -> str:
    """The leading whitespace of a line."""
    return line[: len(line) - len(line.lstrip())]


def _left(lines: list[str], counts: Counter) -> list[str]:
    """The lines the counts do not hold, in order."""
    counts, out = Counter(counts), []
    for line in lines:
        if counts[line] > 0:
            counts[line] -= 1
        else:
            out.append(line)
    return out


def _pair_all(r_left: list[str], a_left: list[str], pairs: Counter) -> tuple[list[str], list[str]]:
    """Take out, for each (old, new) pair, up to its count of removed lines reading old and added lines reading new with
    the same indent, in order; the lines left of each. Each distinct pair costs the lines it names, never every line."""
    removed_at: dict[str, list[int]] = {}
    for i, r in enumerate(r_left):
        removed_at.setdefault(r.strip(), []).append(i)
    have: dict[str, Counter] = {}
    for a in a_left:
        have.setdefault(a.strip(), Counter())[_indent(a)] += 1
    dropped_r: set[int] = set()
    dropped_a: Counter = Counter()
    for (old, new), count in pairs.items():
        indents = have.get(new)
        todo = min(count, sum(indents.values())) if indents else 0
        for i in removed_at.get(old, ()):
            if todo <= 0:
                break
            indent = _indent(r_left[i])
            if i not in dropped_r and indents[indent] > 0:
                indents[indent] -= 1
                dropped_r.add(i)
                dropped_a[(indent, new)] += 1
                todo -= 1
    kept_r = [r for i, r in enumerate(r_left) if i not in dropped_r]
    kept_a = []
    for a in a_left:
        key = (_indent(a), a.strip())
        if dropped_a[key] > 0:
            dropped_a[key] -= 1
        else:
            kept_a.append(a)
    return kept_r, kept_a


# the keys of a notebook cell: lines of the file's own layout, not of a cell's text
_CELL_KEYS = re.compile(r'\s*"(?:cell_type|execution_count|id|metadata|outputs|source)"\s*:.*|\s*[\[\]{}],?\s*')


def _notebook_lines(lines: tuple[str, ...]) -> list[str]:
    """A notebook diff's lines as text: a JSON string line is the source line it holds; a cell's layout is dropped."""
    out = []
    for line in lines:
        text = line.strip()
        text = text.removesuffix(",")
        if len(text) >= 2 and text[0] == text[-1] == '"':
            try:
                out.append(json.loads(text).rstrip("\n"))
                continue
            except ValueError:
                pass
        if not _CELL_KEYS.fullmatch(line):
            out.append(line)
    return out


def _moved(hunk: Hunk, moves, gone: set[str], unindexed: set[str]) -> bool:
    """Whether a move removes the hunk's path, or puts it there (the destination, or a removed source file's new place)."""
    path = hunk.path
    for source, dest, name, kept in moves:
        removal = not hunk.added and ((kept and path in unindexed) or path in gone)
        if removal and source is not None and (path == source or path.startswith(source + "/")):
            return True
        if dest is None:
            continue
        base = {dest, posixpath.normpath(posixpath.join(dest, name))}
        if path in base:
            return True
        for root in base:
            if source is not None and path.startswith(root + "/") and f"{source}/{path[len(root) + 1:]}" in gone:
                return True
    return False


def _explained(hunk: Hunk, edits, writes: set[str], moves, gone: set[str], unindexed: set[str], after: _After) -> bool:
    """Whether a command touched the path, or the EDITs hold every hunk line, unindented first lines paired exactly.

    A command's write or move does not explain lines a commit that landed after the session also changed.
    """
    if (hunk.path in writes or _moved(hunk, moves, gone, unindexed)) and not after.touches(hunk):
        return True
    on_path = edits.get(hunk.path)
    if not on_path:
        return False
    if not hunk.added and not hunk.removed:
        return True
    added, removed, pairs = Counter(), Counter(), Counter()
    for e in on_path:
        added.update(e.added)
        removed.update(e.removed)
        pairs.update(e.pairs)
    new_lines, old_lines = hunk.added, hunk.removed
    if hunk.path.endswith(".ipynb") and any(e.notebook for e in on_path):
        new_lines, old_lines = _notebook_lines(new_lines), _notebook_lines(old_lines)
    a_left = _left([x.rstrip() for x in new_lines], added)
    r_left = _left([x.rstrip() for x in old_lines], removed)
    r_left, a_left = _pair_all(r_left, a_left, pairs)
    return not a_left and (not r_left or any(e.removed_unknown for e in on_path))


def _session_touched(hunk: Hunk, edits, writes: set[str], moves, gone: set[str], unindexed: set[str], clock: _Clock,
                     repo: Path) -> bool:
    """Whether the session itself changed the hunk's path: an edit, a command, a commit during it, or work left over."""
    path = hunk.path
    return path in edits or path in writes or _moved(hunk, moves, gone, unindexed) or path in clock.session_paths()


def _after_gaps(after: _After, paths: set[str], clock: _Clock, timeline: Timeline) -> list[Gap]:
    """One note per path with no agent record that a commit landed after the session changed, when `findings` has none.

    `findings.changed_after_session` names a path by a commit dated after the session. A commit dated earlier that was
    merged, rebased or pulled in after it is only found here.
    """
    stamps = [t for t in (_seconds(e.timestamp) for e in timeline.events) if t is not None]
    seen_by_findings = max(stamps) + SESSION_END_GRACE if stamps else math.inf
    out = []
    for path in sorted(paths):
        commits = after.commits.get(path, ())
        if not commits or any(clock.dated[c] > seen_by_findings for c in commits):
            continue
        out.append(Gap("changed_after_session", f"Changed after the session, not judged: `{inline(untrusted(path))}` (commit `{commits[0][:7]}`).", (), None))
    return out


def _check_gaps(paths: set[str]) -> list[Gap]:
    """A note per file that decides what the check runs or how it is read and that others changed after the session."""
    return [Gap("check_defining_changed_after_session",
                (f"`{inline(untrusted(path))}` controls what the check runs. It changed after the session, so the result depends on that "
                "change."), (), None) for path in sorted(paths)]


def _unlinked_edits(timeline: Timeline, root: str, paths: set[str]) -> list[Gap]:
    """A note for each path with no agent record that an agent whose record could not be linked has an edit to."""
    named: set[str] = set()
    for event in timeline.events:
        if event.kind is not Kind.EDIT or event.status is Status.FAILED or _linked(timeline, event):
            continue
        rel = _relative(str(event.detail.get("path") or ""), root, timeline.cwd)
        if rel in paths:
            named.add(rel)
    return [Gap("unlinked_edit", (f"A record not linked to this session edited `{inline(untrusted(path))}`. It was not used to explain "
                                 "the change."), (), None)
            for path in sorted(named)]


def _late_paths(repo: Path, start: str, last_check: str | None, paths: set[str], clock: _Clock,
                opaque: list[float | None], runners: tuple[str, ...] | None = None) -> set[str]:
    """The paths that are uncommitted, or changed by a commit made during the session after the last check; all when
    no check ran.

    Lateness follows the session's events, not a commit's date. A commit that landed after the session ended is not
    the session's, whoever made it, except a file that decides what the check runs or how it is read (the setting, a
    runner config, a test file). A change in a commit a linked agent's `git commit` made, with no edit to explain it,
    is the agent's own when a script ran before the last check and none after it: its content was there when it ran.
    """
    if not paths:
        return set()
    if last_check is None:
        return set(paths)
    late = {path for _, path in uncommitted(repo)} & paths
    cutoff = epoch(last_check)
    before_only = bool(opaque) and all(t is not None and t <= cutoff for t in opaque)
    for commit in clock.commits:
        when = clock.when(commit)
        if commit in clock.suspect:
            late |= set(changed_paths(repo, commit)) & paths
            continue
        if when <= cutoff or (commit in clock.agent and before_only):
            continue
        # what lands after the session is not the session's, except a change to the setting the check itself reads
        named = paths if when <= clock.end else {p for p in paths if defines_check(p, runners)}
        if named:
            late |= set(changed_paths(repo, commit)) & named
    return late


def _others_changed(repo: Path, last_check: str | None, clock: _Clock) -> set[str]:
    """What commits after the last check, made by no linked agent, changed."""
    own = set(_own_after(last_check, clock))
    if last_check is None:
        return set()
    cutoff = epoch(last_check)
    return {p for c in clock.commits if c not in own and clock.when(c) > cutoff for p in changed_paths(repo, c)}


def _own_after(last_check: str | None, clock: _Clock) -> tuple[str, ...]:
    """The commits after the last check that a linked agent made, or that cannot be told from one: all of them when
    the record shows the session could date or delay a commit."""
    if last_check is None:
        return ()
    cutoff = epoch(last_check)
    return tuple(c for c in clock.commits
                 if (clock.forged or c in clock.agent or c in clock.suspect) and clock.when(c) > cutoff)


def _opaque_times(timeline: Timeline) -> list[float | None]:
    """When each linked command ran whose writes are not on the page: a script, an inline program, or an unread one."""
    out: list[float | None] = []
    for event in sorted(timeline.events, key=lambda e: e.seq):
        command = event.detail.get("command")
        if event.kind is Kind.SHELL and isinstance(command, str) and _linked(timeline, event):
            cwd = event.detail.get("cwd") or timeline.cwd or "/"
            if any(_opaque(c) for c in parse(command, cwd)):
                out.append(_seconds(event.timestamp))
    return out


def _opaque(command) -> bool:
    """Whether a command runs a program the record does not show: an interpreter on a file or code, or a script."""
    argv = command.argv
    if command.unparsed:
        return True
    if not argv or command.script_read or command_writes(argv, command.cwd or "/", ""):
        return False
    head = re.sub(r"(?<![\d.])[\d.]+$", "", os.path.basename(argv[0]))
    if head in _SCRIPT_RUNNERS:
        args = argv[1:]
        return "-m" not in args and any(a == "-" or not a.startswith("-") or a in ("-c", "-e", "-E") for a in args)
    return "/" in argv[0] and not is_absolute(argv[0])
