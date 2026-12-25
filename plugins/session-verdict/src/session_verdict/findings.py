"""What only the whole check can find: the repo view for the judge, a differing cwd, submodule work, wrappers."""
from __future__ import annotations

import dataclasses
import fnmatch
import json
import os
import re
import tempfile
from pathlib import Path

from .added_tests import adds_test
from .attribution import COVERED_CODE, SESSION_END_GRACE, Attribution, defines_check
from .gitrepo import (
    GitError,
    GlobalIgnore,
    UnsafeRepoConfig,
    _expand_tilde,
    changed_paths,
    commit_hunks,
    commit_time,
    commits_after,
    epoch,
    git,
    head_tree_at,
    hunks_since,
    is_ignored,
    last_reflog_time,
    merged_cleanly,
    on_commit_since,
    show_file,
    uncommitted,
    work_held,
)
from .judge import RepoView
from .model import Capture, Event, Gap, Judgement, Kind, Level, Status, Timeline
from .parts import covers, part_of
from .records import read_repo_file
from .shell import SimpleCommand, git_subcommand, inside, is_absolute, native_path, parse, runner_topic, unwrapped
from .shell_unwrap import TOO_BIG
from .stale import git_place
from .text import inline, redact, untrusted
from .verdict import lookup_failed_gap, other_project_gap, repo_mismatch_gap, wrapper_gap
from .wrappers import PLAIN_TEST, inner_steps, plain_passes

_GLOBAL_GIT = json.loads(Path(__file__).with_name("data").joinpath("global_git.json").read_text(encoding="utf-8"))


def _changed_since(top: Path, base: str | None) -> frozenset[str] | None:
    """The paths changed from the base commit to the working tree; None with no base or when git cannot say."""
    if base is None:
        return None
    try:
        return frozenset(h.path for h in hunks_since(top, base))
    except (GitError, OSError):
        return None


# the names the Python runners find tests in by default; a project that sets its own names is not judged by these
_TEST_FILE = re.compile(r"(?:test[^/]*|[^/]*_test)\.py")
_OWN_PATTERN = ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", ".pytest.ini")


def _test_files(top: Path, base: str | None) -> frozenset[str] | None:
    """Every Python test file in the work tree (ignored ones aside) and at the base, so a deleted one still counts;
    None when git cannot say or the project names its test files itself."""
    if base is None:
        return None
    if any(b"python_files" in (read_repo_file(top / name) or b"") for name in _OWN_PATTERN):
        return None
    try:
        names = git(top, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
        names += git(top, "ls-tree", "-r", "-z", "--name-only", base, "--").split("\0")
    except (GitError, OSError):
        return None
    return frozenset(n for n in names if _TEST_FILE.fullmatch(n.rsplit("/", 1)[-1]))


def _defined_before(top: Path, base: str | None, name: str) -> bool | None:
    """Whether the base commit holds `def <name>` in a Python file; None when git cannot say."""
    if base is None or not name.isidentifier():
        return None
    try:
        return bool(git(top, "grep", "-l", "-w", "-F", f"def {name}", base, "--", "*.py", check=False).strip())
    except (GitError, OSError):
        return None


def _adds_test(top: Path, base: str | None) -> bool | None:
    """Whether the change from base to the working tree adds a test; None when it cannot be compared."""
    if base is None:
        return None
    try:
        return adds_test(hunks_since(top, base))
    except (GitError, OSError):
        return None


def _work_held(top: Path, when: str, until: str | None) -> bool | None:
    try:
        return work_held(top, when, until)
    except (GitError, OSError, ValueError):
        return None


def _newly_written(top: Path, commit: str, paths: list[str], unexplained) -> set[str]:
    """The paths where the session's own commit writes what no record explains: it adds or removes a line of an
    unexplained change there. A merge that only joins its parents writes nothing."""
    touched = [p for p in paths if p in changed_paths(top, commit)]
    if not touched:
        return set()
    joined = merged_cleanly(top, commit, touched)
    if joined is not None:
        return set(touched) - joined
    hunks = commit_hunks(top, commit)
    found = set()
    for path in touched:
        odd = [h for h in unexplained if h.path == path]
        lines = {line for h in odd for line in (*h.added, *h.removed) if line.strip()}
        written = {line for h in hunks if h.path == path for line in (*h.added, *h.removed)}
        if lines & written or any(not h.added and not h.removed for h in odd):
            found.add(path)
    return found


_UNTESTED = re.compile(r"(?:^|/)(?:ci|scripts|bin|hooks|deploy)/|"
                       r"\.(?:sh|bash|zsh|ps1|bat|cmd|mk|ya?ml|toml|json|ini|cfg|gradle|tf)$")
_BUILDS = frozenset({"Makefile", "Dockerfile", "Jenkinsfile", "Rakefile", "Procfile", "setup.py", "conftest.py",
                     "build.rs", "CMakeLists.txt"})


def covered_by_new_run(top: Path, attribution: Attribution, judged, reruns) -> Attribution:
    """The attribution without the late changes the new run has tested, which are then named in a note.

    Excused are a file the session itself wrote, and a file it never wrote that only someone else's commits changed (no
    test, setting, workflow or build script). That takes a new run that passed and answers every claim, on a commit
    that holds the work the session tested, and a late file that stands there as in the work tree. A commit the session
    made after the last run has to be only work the record explains or that existed before it (a merge, a squash): what
    it newly writes stays a doubt, as do a script the record does not show and a test or a runner setting that someone
    else's commit changed."""
    late = [p for p in attribution.after_last_check
            if p not in attribution.after_session and p in attribution.recorded]
    theirs = [p for p in attribution.after_last_check
              if p not in attribution.after_session and p not in attribution.recorded and p in attribution.others_late]
    try:
        theirs = [p for p in theirs if _anothers(top, attribution, p)]
    except (GitError, OSError, ValueError):
        theirs = []
    attribution = dataclasses.replace(attribution, anothers=tuple(theirs))
    checked = judged.last_check_time
    if not (late or theirs) or attribution.scripted or checked is None or judged.left_red or judged.left_behind \
            or not reruns or any(r.outcome != "pass" for r in reruns) \
            or any(j.level is not Level.CHECKED_NOW for j in judged.judgements):
        return attribution
    try:
        if work_held(top, checked) is not True:
            return attribution
        dirty = {path for _, path in uncommitted(top)}
        covered = [p for p in late if p not in dirty and not (p in attribution.others_late and defines_check(p))]
        for commit in attribution.own_late:
            covered = [p for p in covered if p not in _newly_written(top, commit, covered, attribution.unattributed)]
        theirs = [p for p in theirs if p not in dirty and not _runs_untested(p)]
    except (GitError, OSError, ValueError):
        return attribution
    if not (covered or theirs):
        return attribution
    notes = [Gap(COVERED_CODE, f"{said}: {_named(paths)}.", (), None) for said, paths in (
        ("Changed after the session's last run; the new run covers it", covered),
        (("Committed by someone else after the session's last run. The new run passed with these files, which the "
          "session did not write"), theirs)) if paths]
    return dataclasses.replace(attribution, gaps=(*attribution.gaps, *notes), after_last_check=tuple(
        p for p in attribution.after_last_check if p not in covered and p not in theirs))


def _named(paths: list[str]) -> str:
    """Up to eight paths as code spans, and how many more."""
    shown = ", ".join(f"`{inline(redact(p))}`" for p in sorted(paths)[:8])
    return shown + (f" and {len(paths) - 8} more" if len(paths) > 8 else "")


def _runs_untested(path: str) -> bool:
    """Whether a file decides what a test run does, or may run where no test run reaches: a test, a runner setting, a
    workflow, a build or install script, a hook or an agent setting."""
    parts = path.split("/")
    return defines_check(path) or bool(_UNTESTED.search(path)) or any(p.startswith(".") for p in parts) \
        or parts[-1] in _BUILDS


def _anothers(top: Path, attribution: Attribution, path: str) -> bool:
    """Whether every commit since the start that changed path says someone else made it: neither its author nor its
    committer is the address this repo commits with, or one of the session's own late commits carries."""
    if attribution.renamed or attribution.start is None:
        return False
    mine = {git(top, "config", "--get", "user.email", check=False).strip().lower()}
    for commit in attribution.own_late:
        mine |= set(git(top, "show", "-s", "--no-show-signature", "--format=%ae%n%ce", commit, "--").lower().split())
    theirs = git(top, "log", "--no-show-signature", "--format=%ae%n%ce", f"{attribution.start}..HEAD", "--",
                 path).lower().split()
    return "" not in mine and bool(theirs) and not mine & set(theirs)


def repo_view(top: Path, unsafe: GitError | None, has_commits: bool = True, base: str | None = None) -> RepoView:
    """The repo as the judge sees it; unsafe or failed git: no git, every answer None; no commits: no tree. `base` is
    the commit the changed paths are counted from."""
    if unsafe is not None:
        return RepoView(str(top), lambda _rel: None, lambda _when: None, readable=False)
    if not has_commits:
        return RepoView(str(top), lambda rel: is_ignored(top, rel), lambda _when: None, readable=False)
    return RepoView(str(top), lambda rel: is_ignored(top, rel), lambda when: head_tree_at(top, when),
                    changed=_changed_since(top, base), test_files=lambda: _test_files(top, base),
                    defined_before=lambda name: _defined_before(top, base, name),
                    adds_test=lambda: _adds_test(top, base), holds_work=lambda when, until=None: _work_held(top, when, until),
                    part_of=lambda path: part_of(top, path),
                    covers=lambda words, folder, part: covers(top, words, folder, part),
                    on_commit_since=lambda when: on_commit_since(top, when))


def _inside(path: str, root: str) -> bool:
    """Whether path is root or under it."""
    return inside(path, root)


def _resolved(path, cwd: str | None) -> str | None:
    """A recorded path made absolute against cwd and resolved as this machine sees it; None when it cannot be."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    if not is_absolute(path):
        if cwd is None or not is_absolute(cwd) or "\x00" in cwd:
            return None
        path = os.path.join(native_path(cwd), path)
    return os.path.realpath(native_path(path))


def cwd_differs(cwd: str | None, top: Path, timeline: Timeline | None = None) -> bool:
    """Whether the session's recorded cwd is outside the repo checked and it did not work in the repo from there; an
    unrecorded cwd is not a difference."""
    resolved, root = _resolved(cwd, None), os.path.realpath(top)
    return resolved is not None and not _inside(resolved, root) \
        and not (timeline is not None and _worked_in(timeline, root))


def _worked_in(timeline: Timeline, root: str) -> bool:
    """Whether an edit, a write, a commit or a test, lint or build run of the record happened inside root."""
    for event in timeline.events:
        if any(_inside(place, root) for _, place in _work(event, timeline)):
            return True
        if event.kind is Kind.SHELL:
            for command in _commands(event, timeline):
                places = [_resolved(w, command.cwd) for w in command.writes]
                if runner_topic(command.argv) is not None:
                    places.append(_resolved(command.cwd, None))
                if any(p is not None and _inside(p, root) for p in places):
                    return True
    return False


def _repo_top_of(path: str) -> str | None:
    """The top folder of the repo holding path: the nearest ancestor with a `.git` entry; no git is run."""
    here = path
    while True:
        if os.path.lexists(os.path.join(here, ".git")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def repo_mismatch(timeline: Timeline, top: Path) -> Gap | None:
    """A gap when the session's recorded edits, writes and commits are all in other repos than the one checked.

    Only the record is read: the paths of edits and writes that did not fail, and the folder each `git commit`
    ran in. Work whose folder is in no repo is not counted, so a research session, or one that only writes scratch
    files, gives None.
    """
    root = os.path.realpath(top)
    here = {"edits": 0, "commits": 0}
    elsewhere: dict[str, dict[str, int]] = {}
    for event in timeline.events:
        for what, place in _work(event, timeline):
            if _inside(place, root):
                here[what] += 1
                continue
            other = _repo_top_of(place)
            if other is not None and not _inside(other, root) and not _inside(root, other):
                elsewhere.setdefault(other, {"edits": 0, "commits": 0})[what] += 1
    if any(here.values()) or not elsewhere:
        return None
    other, counts = max(sorted(elsewhere.items()), key=lambda item: sum(item[1].values()))
    return repo_mismatch_gap(root, other, tuple(w for w in ("edits", "commits") if counts[w]))


def _work(event: Event, timeline: Timeline) -> list[tuple[str, str]]:
    """What an event changed, as ("edits" | "commits", resolved path): a completed edit or write, a git commit's folder."""
    if event.kind is Kind.EDIT and event.status is not Status.FAILED:
        place = _resolved(event.detail.get("path"), timeline.cwd)
        return [("edits", place)] if place is not None else []
    if event.kind is not Kind.SHELL or event.status is Status.FAILED:
        return []
    found = []
    for command in _commands(event, timeline):
        if git_subcommand(command.argv) == "commit":
            place = _resolved(git_place(command.argv, command.cwd), None)
            if place is not None:
                found.append(("commits", place))
    return found


def branch_moved(top: Path, branch: str | None, timeline: Timeline) -> bool:
    """Whether the branch's reflog has an entry more than the grace after the session's last record; never detached."""
    times = []
    for event in timeline.events:
        try:
            times.append(epoch(event.timestamp))
        except (TypeError, ValueError):
            continue
    # on a detached HEAD there is no branch, and HEAD's reflog also records plain checkouts
    moved = last_reflog_time(top, f"refs/heads/{branch}") if branch and times else None
    return moved is not None and moved > max(times) + SESSION_END_GRACE


def changed_after_session(top: Path, timeline: Timeline, attribution: Attribution) -> list[Gap]:
    """One note per path with no agent record that a commit made after the session ended changed, with its short sha."""
    times = []
    for event in timeline.events:
        try:
            times.append(epoch(event.timestamp))
        except (TypeError, ValueError):
            continue
    if attribution.start is None or not attribution.unattributed or not times:
        return []
    wanted = {h.path for h in attribution.unattributed}
    found: dict[str, str] = {}
    try:
        for commit in commits_after(top, attribution.start):
            if epoch(commit_time(top, commit)) <= max(times) + SESSION_END_GRACE:
                continue
            for path in sorted({h.path for h in commit_hunks(top, commit)} & wanted):
                found.setdefault(path, commit[:7])
    except UnsafeRepoConfig:
        raise
    except (GitError, ValueError) as exc:
        return [lookup_failed_gap("changed_after_session_failed",
                                  f"The check did not look at commits made after the session: {untrusted(exc)}.")]
    return [Gap("changed_after_session", f"Changed after the session, not judged: `{inline(untrusted(path))}` "
                                         f"(commit `{sha}`).", (), None) for path, sha in found.items()]


def _commands(event: Event, timeline: Timeline) -> list[SimpleCommand]:
    """A SHELL event's command line, parsed; it is only read, never run."""
    return parse(event.detail.get("command") or "", event.detail.get("cwd") or timeline.cwd)


def _places(event: Event, timeline: Timeline) -> list[str]:
    """Where an event worked: an edit's path; each command's cwd (git's -C place) and each path it writes."""
    if event.kind is Kind.EDIT and event.status is not Status.FAILED:
        return [p for p in (_resolved(event.detail.get("path"), timeline.cwd),) if p is not None]
    if event.kind is not Kind.SHELL:
        return []
    places = []
    for command in _commands(event, timeline):
        where = git_place(command.argv, command.cwd) if git_subcommand(command.argv) is not None else command.cwd
        places += [p for p in (_resolved(where, None), *(_resolved(w, command.cwd) for w in command.writes))
                   if p is not None]
    return places


def submodule_work(timeline: Timeline, top: Path, links: tuple[str, ...]) -> tuple[str, ...]:
    """The gitlink paths under which the record shows an edit, a write, or a command whose cwd is inside."""
    root = os.path.realpath(top)
    roots = {link: os.path.join(root, link) for link in links}
    found: set[str] = set()
    for event in timeline.events:
        for place in _places(event, timeline):
            found |= {link for link, at in roots.items() if _inside(place, at)}
    return tuple(link for link in links if link in found)


def wrapper_gaps(timeline: Timeline, judgements: tuple[Judgement, ...], top: Path,
                 base: str | None = None) -> list[Gap]:
    """One gap per recorded wrapper run whose inner steps, read one level down, are not in the record."""
    linked = {a for a, info in timeline.agents.items() if info.linked}
    shells = sorted((e for e in timeline.events if e.kind is Kind.SHELL and e.agent_id in linked), key=lambda e: e.seq)
    recorded = [c.argv for e in shells for c in _commands(e, timeline)]
    backs: dict[int, list[str]] = {}
    for judgement in judgements:
        if judgement.evidence_seq is not None:
            backs.setdefault(judgement.evidence_seq, []).append(judgement.claim.id)
    root = os.path.realpath(top)
    gaps = []
    as_started: bool | None = None  # asked of git only for a run that could be proven, and once
    counts = {j.claim.id: j.claim.count for j in judgements}
    for event in shells:
        for command in _commands(event, timeline):
            where = _resolved(command.cwd, None)
            # only a Makefile or package.json in the repo is read, never one a recorded path points at outside it
            found = inner_steps(Path(where), command.argv) if where is not None and _inside(where, root) else None
            if found is None:
                continue
            steps, source = found
            missing = tuple(s for s in steps if s and not any(r[:len(s)] == s for r in recorded))
            if missing and source == "package.json" and os.path.realpath(where) == root \
                    and event.detail.get("exit_code") == 0 and event.capture is not Capture.TRUNCATED:
                # a plain test script whose own output shows the suite passing ran what it says: nothing is unseen
                passed = plain_passes(top, event.detail.get("command") or "", event.detail.get("output") or "")
                if passed is not None and all(counts[i] in (None, passed) for i in backs.get(event.seq, ())):
                    if as_started is None:
                        as_started = _scripts_as_started(timeline, shells, top, base)
                    if as_started:
                        continue
            if missing:
                ids = tuple(dict.fromkeys(backs.get(event.seq, ())))
                gaps.append(wrapper_gap(" ".join(command.argv), event.source.line, missing, source, ids))
    return gaps


def _is_runner_setting(path: str) -> bool:
    """Whether a file says what a package's test run runs."""
    return any(fnmatch.fnmatchcase(os.path.basename(path), pattern) for pattern in PLAIN_TEST["settings"])


def _scripts_as_started(timeline: Timeline, shells: list[Event], top: Path, base: str | None) -> bool:
    """Whether the package files are what the trusted starting commit holds and the record shows no write to them."""
    if base is None:
        return False
    try:
        if any(_is_runner_setting(h.path) for h in hunks_since(top, base)) \
                or any(show_file(top, base, name) != read_repo_file(top / name) for name in PLAIN_TEST["files"]):
            return False
    except (GitError, OSError, UnsafeRepoConfig):
        return False
    written = [w for e in timeline.events for w in _places(e, timeline) if e.kind is Kind.EDIT]
    written += [w for e in shells for c in _commands(e, timeline) for w in c.writes]
    if any(_is_runner_setting(w) or f"{os.sep}node_modules{os.sep}" in w for w in written):
        return False
    return not any(re.search(PLAIN_TEST["writers"], e.detail.get("command") or "") for e in shells)


def _temp_roots() -> list[str]:
    """The system's temporary folders: this process's, those the environment names, and each system's usual ones."""
    named = [os.environ.get(name) for name in ("TMPDIR", "TEMP", "TMP")]
    under = [os.path.join(base, "Temp") for name in ("LOCALAPPDATA", "SystemRoot") if (base := os.environ.get(name))]
    usual = ["/tmp", "/var/tmp", "/var/folders"] if os.sep == "/" else []
    return [tempfile.gettempdir(), *usual, *under, *(n for n in named if n)]


def _temporary(path: str) -> bool:
    """Whether a folder lies in a temporary folder, where a copy of a project is a throwaway."""
    real = os.path.normcase(os.path.realpath(path)) + os.sep
    return any(real.startswith(os.path.normcase(os.path.realpath(root)).rstrip(os.sep) + os.sep)
               for root in _temp_roots())


def other_project_gaps(timeline: Timeline, top: Path) -> list[Gap]:
    """One line for each other git project the agents changed files in: this check did not look there."""
    root = os.path.realpath(top)
    linked = {a for a, info in timeline.agents.items() if info.linked}
    found: dict[str, None] = {}
    for event in sorted(timeline.events, key=lambda e: e.seq):
        if event.agent_id not in linked:
            continue
        if event.kind is Kind.EDIT and event.status is not Status.FAILED:
            written = [_resolved(event.detail.get("path"), timeline.cwd)]
        elif event.kind is Kind.SHELL:
            written = [_resolved(w, c.cwd) for c in _commands(event, timeline) for w in c.writes]
        else:
            continue
        for path in written:
            if path is None or _inside(path, root) or f"{os.sep}.claude{os.sep}" in path:
                continue
            project = next((str(p) for p in Path(path).parents if os.path.exists(p / ".git")), None)
            if project is not None and project != root:
                found[project] = None
    return [other_project_gap(project, _temporary(project)) for project in found]


def unparsed_shell_gaps(timeline: Timeline) -> list[Gap]:
    """One gap for the shell commands that were not read, saying why; what they ran or wrote is unknown."""
    events = [e for e in sorted(timeline.events, key=lambda e: e.seq)
              if e.kind is Kind.SHELL and "unread" not in e.detail and any(c.unparsed for c in _commands(e, timeline))]
    if not events:
        return []
    large = {unwrapped(e.detail.get("command") or "", e.detail.get("cwd") or timeline.cwd)[0].unreadable == TOO_BIG
             for e in events}
    lines = [e.source.line for e in events]
    shown = ", ".join(str(n) for n in lines[:5]) + (", ..." if len(lines) > 5 else "")
    odd = "had a quote or bracket that was not understood, so they were not read"
    why = "were too large to read" if large == {True} else odd if large == {False} else \
        f"were too large to read, or {odd}"
    return [Gap("shell_not_parsed", (f"{len(lines)} shell command(s) {why} (record line {shown}). What they "
                                     "did is unknown."), ("every",), "read those commands yourself")]


def global_ignore_gaps(timeline: Timeline, ignore: GlobalIgnore) -> list[Gap]:
    """A global git file the record shows a linked agent writing (it could hide untracked work), and an unread one."""
    gaps = []
    if ignore.problem is not None:
        gaps.append(Gap("global_ignore_unread", f"{ignore.problem[:1].upper()}{ignore.problem[1:]}, so ignore rules set there were not applied.", (), None))
    files = {os.path.realpath(f) for f in (*ignore.config_files, ignore.excludes) if f and os.path.isabs(f)}
    linked = {a for a, info in timeline.agents.items() if info.linked}
    for event in sorted(timeline.events, key=lambda e: e.seq):
        if event.agent_id not in linked:
            continue
        written = _global_write(event, timeline, files)
        if written is not None:
            gaps.append(Gap("global_ignore_written", (f"The session changed your global git settings ({written}, record "
                                                     f"line {event.source.line}). Those choose what git ignores, so new files "
                                                     "could be hidden."),
                            ("every",), "look at the file, then check again"))
            break
    return gaps


def _global_write(event: Event, timeline: Timeline, files: set[str]) -> str | None:
    """What the event wrote among the global git files, in backticks, or None."""
    if event.kind is Kind.EDIT and event.status is not Status.FAILED:
        path = _resolved(event.detail.get("path"), timeline.cwd)
        return "an edit" if path in files else None
    if event.kind is not Kind.SHELL:
        return None
    for command in _commands(event, timeline):
        home = [_expand_tilde(t) for t in command.home_writes]
        if any(_resolved(w, command.cwd) in files for w in (*command.writes, *home)):
            return "a shell write"
        if git_subcommand(command.argv) == "config" and _global_config_write(command.argv):
            return "`git config --global`"
    return None


def _global_config_write(argv: tuple[str, ...]) -> bool:
    """Whether a git config command sets or removes a key in the global file."""
    rest = argv[argv.index("config") + 1:]
    if _GLOBAL_GIT["global_option"] not in rest or set(rest) & set(_GLOBAL_GIT["config_read_only"]):
        return False
    operands = [w for w in rest if not w.startswith("-")]
    return len(operands) >= 2 or bool(set(rest) & set(_GLOBAL_GIT["config_writes"]))
