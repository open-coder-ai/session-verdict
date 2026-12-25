"""Command line: the check pipeline and its outputs, the session list, and the four printed lines."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import html
import json
import os
import re
import stat
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import __version__, added_tests, forged, fsops, recorded_check, sessions, vendor_check, weaken
from . import asks as asks_mod
from . import detect as detect_mod
from .actions import same_file
from .attribution import Attribution, attribute, known_runners
from .claims import Claims, collect, in_session_cutoff
from .commit_held import History
from .commit_rows import confirm
from .commit_rules import ordered_files
from .export import MAX_ARTIFACT_BYTES, bounded_record, run_info_json
from .findings import (
    _work,
    branch_moved,
    changed_after_session,
    covered_by_new_run,
    cwd_differs,
    global_ignore_gaps,
    other_project_gaps,
    repo_mismatch,
    repo_view,
    submodule_work,
    unparsed_shell_gaps,
    wrapper_gaps,
)
from .gitrepo import (
    BaseInfo,
    GitError,
    GitTooOld,
    RepoFacts,
    UnsafeRepoConfig,
    commits_after,
    config_guard,
    epoch,
    git,
    gitlinks,
    global_ignore,
    hunks_since,
    inside_work_tree,
    iso,
    read_cache,
    repo_facts,
    require_git,
    resolve_base,
    show_file,
    uncommitted,
    untracked_budget,
    untracked_unread,
)
from .helper_work import helper_work_gaps
from .html_report import render_html
from .html_report import shown_time as _shown_time
from .judge import Judged, judge
from .lineage import build_timeline
from .locate import (
    LocateError,
    config_dir,
    earlier_session_ids,
    find_session_or_file,
    latest_candidate,
    list_candidates,
    valid_session_id,
)
from .model import Actor, Gap, Kind, RerunResult, Status, Timeline, Verdict
from .prohibitions import build as build_prohibitions
from .prohibitions import file_like, principal_texts
from .readable import ISSUES, probe, unread_gaps
from .readable import capped as capped_unread
from .readers import CLAUDE, agent_info, agents
from .records import read_repo_file
from .report import MADE_BY, Outcome, RunFacts, activity_line, safety_line, truncation_note
from .rerun import CopyInfo, rerun_all
from .rerun_deps import installs as session_installs
from .risk import ReadFirst, changes_from, read_first, read_text
from .safety import Safety
from .safety import build as build_safety
from .session_start import made_by_session
from .setting import Setting, load_setting, source_line, suggest
from .text import controls, escape, inline, plain, quote, redact, short_id, untrusted
from .vendors import witness
from .verdict import (
    Decision,
    _cap,
    branch_moved_gap,
    config_gap,
    decide,
    git_failed_gap,
    lookup_failed_gap,
    no_change_gap,
    submodule_gap,
)
from .verdict import _paths as _shown_paths

# the report's file name, with the tool's name first: other tools write a report.html too
REPORT_PAGE = "session-verdict-report.html"
RECORD = "record.json"

# the state folder and the report's session id when no session was read
NO_SESSION = "no-session"
_WITHDRAWN = b"<!-- session-verdict: not checked -->"  # how data/not_checked.html begins
_WITHDRAWN_RECORD = b'{"not_checked": '  # how the record written over an earlier one begins
_WRITE_TRIES = 20
_SENTENCES_NAMED = 3  # unread sentences named one by one
_SENTENCE_SHOWN = 160  # characters of an unread sentence that are shown
NO_SESSION_WHY = "without the agent's session I can't check what you asked"
_NO_SESSION_SEEN = ("No session was given, and none was found for this project. A session in a separate git "
                    "folder needs `--repo <worktree path>` or a session file path. Claude Code deletes session "
                    "files after 30 days by default (`cleanupPeriodDays`).")
_NO_SESSION_NEXT = ("run it inside the agent's session, or pass `--session` with a session id or a file path")


# the exit code of the terminal verdict (`session-verdict` with no arguments, or `verdict`): 0 only for Done. 1 is git
# failing and 2 a usage error, as for `check`; `check` itself still exits 0 whenever a verdict was written.
VERDICT_EXIT = {Verdict.DONE: 0, Verdict.PARTLY: 3, Verdict.NOT_DONE: 4, Verdict.CANT_TELL: 5}


class UsageError(Exception):
    """The command line asks for something that cannot be done; the message says why."""


@dataclass(frozen=True)
class CheckResult:
    """What a check wrote: the verdict, its reason, the paths of the report and record.json, and the report's SHA-256.

    why is the decision's reason sentence as the decision wrote it; the printed line cleans it first (_why_line).
    """

    verdict: Verdict
    why: str
    report_path: Path
    record_path: Path
    sha256: str
    activity: str | None = None  # the one Actions and Prohibitions line; None when no action row exists
    safety: str | None = None  # the one Touches safety line; None when nothing touched safety


@dataclass
class _Side:
    """What the repo gave: its facts, top folder, base, setting, re-runs, and the unsafe config that stopped git."""

    facts: RepoFacts
    top: Path
    base: BaseInfo
    setting: Setting | None = None
    setting_gap: Gap | None = None
    reruns: tuple[RerunResult, ...] = ()
    copy: CopyInfo | None = None
    unsafe: UnsafeRepoConfig | None = None
    top_known: bool = False
    failed: GitError | None = None
    base_chosen: str = "origin/HEAD"
    changes: list | None = None  # the hunks from the base to the work tree, read once (see _changes)
    uncommitted: tuple[str, ...] = ()  # paths uncommitted in the work tree, read when no re-run's copy overlays them
    edited_tests: tuple[str, ...] = ()  # old tests changed and not read as looser, as "path::test" (see _cap_reason)
    unread_tests: tuple[str, ...] = ()  # old tests changed whose checks could not be compared


class _Clock:
    """The run's own clock, for run-info.json only."""

    def __init__(self):
        """Note when the run started."""
        self.started = iso(time.time())
        self.last = time.monotonic()
        self.durations: dict[str, float] = {}

    def lap(self, stage: str) -> None:
        """Record the seconds since the last lap under stage."""
        now = time.monotonic()
        self.durations[stage] = round(now - self.last, 3)
        self.last = now


def check(*, session_id: str | None, repo: Path, base: str | None, children: dict[str, Path], out_dir: Path | None,
          config: Path, in_session: bool, agent: str = CLAUDE, source: Path | None = None,
          rerun: bool = False, repo_named: bool = False) -> CheckResult:
    """Judge one session's work in repo and write REPORT_PAGE, record.json and run-info.json outside the repo.

    Claude Code's transcripts are located and read. A session with no Claude Code transcript but a recording (the
    events.jsonl record-event wrote in its state folder) is judged from that recording. Any other session is the
    no-session one, shaped by that agent's allow-list entry (see _no_session_text). Another agent's session file or
    folder (source) is read by that agent's reader (vendors/<agent>.py) and judged the same way.

    With rerun False (the default) nothing the repository holds is executed and no copy of the tree is made: the
    judgement rests on the session's own record. With rerun True the configured commands are re-run in a copy.
    """
    repo = Path(repo).absolute()
    with _OldPages(_page_folders(session_id, source), repo, out_dir):
        return _check(session_id=session_id, repo=repo, base=base, children=children, out_dir=out_dir, config=config,
                      in_session=in_session, agent=agent, source=source, rerun=rerun, repo_named=repo_named)


def _check(*, session_id: str | None, repo: Path, base: str | None, children: dict[str, Path], out_dir: Path | None,
           config: Path, in_session: bool, agent: str, source: Path | None, rerun: bool,
           repo_named: bool) -> CheckResult:
    """The session located and the report folder chosen, then the check in it."""
    clock = _Clock()
    require_git(repo)
    if not repo.is_dir():
        raise UsageError(f"the repo is not a folder: {repo}")
    recording = _recording(config, session_id, agent, children) if source is None else None
    session_file, file_note, folder = None, None, NO_SESSION
    if source is not None:
        session_id, folder = vendor_check.session_name(source)
        file_note = str(source)
    elif recording is not None:
        file_note, folder = str(recording), session_id
    elif session_id is not None and agent == CLAUDE:
        session_file = find_session_or_file(Path(config), session_id,
                                            tuple({str(_repo_root(repo)), os.path.realpath(repo), str(repo)}))
        folder = session_file.stem
        if session_id.endswith(".jsonl"):
            # a file named by path gets a folder of its own, so it cannot overwrite a located session's report
            where = hashlib.sha256(os.fsencode(os.path.realpath(session_file))).hexdigest()[:8]
            folder = f"file-{session_file.stem}-{where}"
            file_note = str(session_file)
    # with no session the checks are still re-run and the changed files listed, but nothing more is judged
    if recording is None and source is None:
        if session_file is None and agent != CLAUDE and in_session and session_id is not None \
                and valid_session_id(session_id):
            # another client's running session: nothing of it is read, but the report goes to the session's own folder,
            # the one asks-path made, and not to the shared no-session one
            folder = session_id
        session_id = NO_SESSION if session_file is None else session_file.stem
    if out_dir is None and not _in_work_tree(repo):
        # a folder in no git repo is refused before anything is written: there is no repo to judge, and the repo-root
        # fallback would otherwise name this folder as the repo that the state folder is inside
        raise UsageError(f"{repo} is not a git repository. Run session-verdict from your project's folder (the one "
                         "with .git), or pass --repo <path>. Nothing was written.")
    root_fd = None
    claim = None
    if out_dir is None:
        root, parts = _state_split(_out_dir(None, folder))
        root_fd = _open_state_root(root, repo)
        claim = (root, parts[:-1], folder, repo)
        folder = _owned_folder(root_fd, root, parts[:-1], folder, repo)
    target = _out_dir(out_dir, folder)
    try:
        # one byte budget for every untracked file this check reads
        with untracked_budget(), read_cache():
            return _check_in(root_fd, target, session_id, repo, base, children, session_file, in_session, clock,
                             file_note, agent, recording, source, claim, rerun, repo_named)
    finally:
        if root_fd is not None:
            os.close(root_fd)


def _check_in(root_fd, target, session_id, repo, base, children, session_file, in_session, clock,
              file_note=None, agent: str = CLAUDE, recording: Path | None = None,
              source: Path | None = None, claim: tuple | None = None, rerun: bool = False,
              repo_named: bool = False) -> CheckResult:
    """The check proper; root_fd is the state root opened once, or None for an explicit --out. claim names the plain
    report folder this repo may own; it is recorded once the state root is vetted."""
    if root_fd is not None:
        _vet_state(*_state_split(target))
        if claim is not None:
            _claim_folder(root_fd, *claim)
    out = _refuse_inside(target, repo)
    # a report folder that cannot be written is refused here, before the re-run, not after it (POSIX only: on Windows
    # the write itself says so, and main turns that into one line)
    if os.name != "nt":
        _probe_folder(_open_out(out) if root_fd is None else _open_state(root_fd, *_state_split(target)), out)
    if session_file is not None:
        timeline = build_timeline(session_file, children)
    elif source is not None:
        timeline = vendor_check.build(agent, source, session_id)
    elif recording is not None:
        timeline = recorded_check.build(recording, session_id)
    else:
        timeline = _empty_timeline()
    has_events = session_file is not None or recording is not None or source is not None
    # an invocation of the checker the transcript shows ends the record in either mode: a check run afterwards from a
    # terminal on a session that ran it itself must not count that run and its set-up as later work
    timeline = probe(timeline, str(repo))
    cutoff = in_session_cutoff(timeline) if has_events else None
    if cutoff is not None:
        # the checker's own calls and everything after them are left out of the judgement
        timeline = dataclasses.replace(timeline, events=[e for e in timeline.events if e.seq < cutoff])
    claims = collect(timeline, cutoff)
    clock.lap("read")
    started = sessions.cursor_start(source) if source is not None and agent == "cursor" else None
    side = _repo_side(repo, base, timeline, session_id if has_events else None, started, rerun)
    clock.lap("repo_and_reruns")
    view = repo_view(side.top, side.unsafe or side.failed, side.facts.has_commits, base=side.base.commit)
    claims = added_tests.with_claims(claims, timeline, view)
    judged = judge(timeline, claims, side.setting, side.reruns, view)
    # with no session no change has an agent record to be compared with, so none is attributed
    attribution = _attribution(side, timeline, judged) if has_events else Attribution((), (), None, ())
    if has_events:
        attribution = covered_by_new_run(side.top, attribution, judged, side.reruns)
    # only a top folder git named is compared: the folder given may be a subfolder of it
    differs = side.top_known and cwd_differs(timeline.cwd, side.top, timeline)
    extra = _extra_gaps(side, timeline, judged, differs, attribution) + _unread_gaps(claims)
    clock.lap("judge")
    # a transcript that carries an earlier session id holds a reopened session's copied history; only an in-session
    # check reads it, since the earlier work it judges is then not covered by this session's base
    earlier = earlier_session_ids(session_file) if in_session and session_file is not None else ()
    outcome = _outcome(side, timeline, claims, judged, attribution, extra, differs, session_id, in_session, out,
                       earlier, rerun, repo_named)
    if not has_events:
        missing, nxt = _no_session_text(agent)
        outcome = dataclasses.replace(outcome, safety=None, decision=without_session(
            outcome.decision, missing, outcome.read_first.unlisted if outcome.read_first else None, nxt))
    elif file_note is not None:
        outcome = dataclasses.replace(outcome, facts=dataclasses.replace(outcome.facts, read_from=file_note))
    if source is not None and witness.is_unwitnessed(agent):
        outcome = dataclasses.replace(outcome, decision=witness.capped(outcome.decision, agent))  # V-D6
    text, kept, total = bounded_record(outcome, timeline, claims, MAX_ARTIFACT_BYTES)
    if kept is not None:
        cut = json.loads(text)["truncated"]
        note = truncation_note(cut, MAX_ARTIFACT_BYTES, kept, total)
        outcome = dataclasses.replace(outcome, facts=dataclasses.replace(outcome.facts, record_note=note))
    page = render_html(outcome, _checked_at(clock.started)).encode("utf-8", "backslashreplace")
    record = text.encode("utf-8", "backslashreplace")
    clock.lap("render")
    # the state folders are opened from the state root's descriptor, link by link, so a swap after the vet cannot
    # redirect them
    folder = _open_out(out) if root_fd is None else _open_state(root_fd, *_state_split(target))
    try:
        _write(folder, REPORT_PAGE, page)
        _write(folder, RECORD, record)
        clock.lap("write")
        _write(folder, "run-info.json", run_info_json(clock.durations, clock.started).encode("utf-8"))
    finally:
        os.close(folder)
    return CheckResult(outcome.decision.verdict, outcome.decision.why, out / REPORT_PAGE, out / "record.json",
                       hashlib.sha256(page).hexdigest(), activity_line(outcome.ledger, outcome.prohibitions),
                       safety_line(outcome.safety))


def _page_folders(session: str | None, source: Path | None = None) -> tuple[str, ...]:
    """The report folder names a check of this session can write to, worked out before the session is looked for."""
    named = str(source) if source is not None else session
    if named is None:
        return (NO_SESSION,)
    if source is None and valid_session_id(named) and not named.endswith(".jsonl"):
        return (named,)
    try:
        path = Path(os.path.abspath(os.path.expanduser(named)))
        where = hashlib.sha256(os.fsencode(os.path.realpath(path))).hexdigest()[:8]
    except (OSError, ValueError):
        return ()
    return tuple(dict.fromkeys(f"file-{name}-{where}" for name in (path.stem, path.name)))


class _OldPages:
    """An earlier check's page and record are withdrawn while a new check runs, so they are never taken for this one's.

    On entry each existing page and record.json of the folders named is replaced by one that says "not checked yet"
    and holds no verdict; when the check stops, it says why. A check that ends well writes its own over them. Only a
    file that is already there is touched: nothing else is made or written.
    """

    def __init__(self, folders: tuple[str, ...], repo: Path, out_dir: Path | None):
        """Name the folders; nothing is opened yet."""
        self.folders, self.repo, self.out_dir = folders, repo, out_dir
        self.pages: list[Path] = []

    def __enter__(self):
        """Find the pages of an earlier check and withdraw them."""
        if self.out_dir is not None:
            found = [Path(self.out_dir).absolute() / REPORT_PAGE]
        else:
            key = _repo_key(self.repo)
            found = [_out_dir(None, name) / REPORT_PAGE for folder in self.folders
                     for name in (folder, f"{folder}-{key}")]
        for page in found:
            old = os.path.lexists(page) or os.path.lexists(page.with_name(RECORD))
            if old and self._replace(page, "Not checked yet", "A check of this session started and has not ended.",
                                     False):
                self.pages.append(page)
        return self

    def __exit__(self, kind, exc, trace) -> bool:
        """When the check stopped, the withdrawn pages say why; a report written meanwhile is left as it is."""
        if exc is not None:
            for page in self.pages:
                self._replace(page, "Not checked", f"The check stopped: {_stop_reason(exc)}", True)
        return False

    def _replace(self, page: Path, head: str, why: str, only_withdrawn: bool) -> bool:
        """Write "not checked" over the page and the record beside it; False, with one line on stderr, when they cannot
        be replaced."""
        try:
            fd = self._folder(page.parent)
            if fd is None:
                return False
            try:
                for name, mark in ((REPORT_PAGE, _WITHDRAWN), (RECORD, _WITHDRAWN_RECORD)):
                    if _is_there(fd, name) and not (only_withdrawn and not _starts(fd, name, mark)):
                        _write(fd, name, _not_checked(name, head, why))
            finally:
                os.close(fd)
        except (OSError, UsageError) as exc:
            print(f"session-verdict: the page at {_terminal(str(page))} is from an earlier check and could not be "
                  f"replaced ({_terminal(_stop_reason(exc))})", file=sys.stderr)
            return False
        return True

    def _folder(self, out: Path) -> int | None:
        """The report folder opened as the check opens it, vetted; None for another repo's plain folder."""
        if self.out_dir is not None:
            _refuse_inside(out, self.repo)
            return fsops.open_dir(out)
        root, parts = _state_split(out)
        root_fd = _open_state_root(root, self.repo)
        try:
            plain_name = out.name in self.folders
            if plain_name and _owned_folder(root_fd, root, parts[:-1], out.name, self.repo) != out.name:
                return None
            return _open_state(root_fd, root, parts)
        finally:
            os.close(root_fd)


def _not_checked(name: str, head: str, why: str) -> bytes:
    """What is written over an earlier check's page or record: not checked, why, and no verdict."""
    if name == RECORD:
        said = controls(escape(untrusted(why)))
        return json.dumps({"not_checked": f"{head}. {said}"}).encode("ascii") + b"\n"
    values = {"__HEAD__": head, "__WHY__": why, "__WHEN__": f"Written {_shown_time(iso(time.time()))}."}
    template = (Path(__file__).with_name("data") / "not_checked.html").read_text(encoding="utf-8")
    text = re.sub(r"__(?:HEAD|WHY|WHEN)__", lambda m: html.escape(controls(escape(untrusted(values[m.group()])))),
                  template)
    return text.encode("utf-8", "backslashreplace")


def _is_there(folder: int, name: str) -> bool:
    """Whether the folder holds name, a link included."""
    try:
        fsops.stat_at(name, folder)
    except FileNotFoundError:
        return False
    return True


def _starts(folder: int, name: str, mark: bytes) -> bool:
    """Whether the file begins with mark: it was withdrawn and no check has written it since."""
    try:
        fd = fsops.open_nofollow(name, os.O_RDONLY, folder)
    except OSError:
        return False
    with os.fdopen(fd, "rb") as f:
        return f.read(len(mark)) == mark


def _stop_reason(exc: BaseException) -> str:
    """Why a check stopped, in one line."""
    if isinstance(exc, (UsageError, LocateError, GitTooOld)):
        return str(exc)
    if isinstance(exc, GitError):
        return f"git failed: {exc}"
    if isinstance(exc, OSError):
        return f"a file operation failed: {exc.strerror or type(exc).__name__}"
    if isinstance(exc, KeyboardInterrupt):
        return "it was interrupted"
    return f"a fault of its own ({type(exc).__name__})"


def _checked_at(started: str) -> str | None:
    """The time the page names for this check: when it started. A test of same-bytes pages leaves it out."""
    return started


def _asks(side: _Side, out: Path, timeline: Timeline, ledger) -> asks_mod.Asks:
    """The agent's asks.json (read as untrusted text) checked against the re-run and the change."""
    raw = read_repo_file(out / asks_mod.FILE, asks_mod.max_file_bytes())
    hunks = None
    if side.facts.is_repo and side.facts.has_commits and side.unsafe is None and side.failed is None:
        try:
            hunks = hunks_since(side.top, side.base.commit or "HEAD")
        except (GitError, UnsafeRepoConfig):
            hunks = None
    return asks_mod.check(raw, side.reruns, side.top, hunks, side.base.commit or "HEAD", timeline.events, ledger)


def _changes(side: _Side) -> list | None:
    """The hunks from the base commit to the working tree, read once; None with no base or when git cannot say."""
    if side.base.commit is None or side.unsafe is not None or side.failed is not None:
        return None
    if side.changes is None:
        try:
            side.changes = hunks_since(side.top, side.base.commit)
        except (GitError, UnsafeRepoConfig):
            return None
    return side.changes


def _cap_reason(side: _Side) -> str | None:
    """Why a re-run that passed cannot reach Done, or None: _config_cap's reason and, best-effort, code the session
    added that can fake a result (forged.py), both when they apply."""
    reason = _config_cap(side) if side.setting is not None else _looser_cap(side)
    hunks = _changes(side) if side.setting is not None else None
    found = forged.suspicious(hunks) if hunks else ()
    if found:
        reason = "; ".join(part for part in (reason, forged.reason(found, _shown_paths)) if part)
    if reason is not None and not any(r.outcome == "pass" for r in side.reruns):
        reason = reason.replace(weaken.GREEN_RERUN, weaken.NOTHING_RERUN)
    return reason


def _tests_judged(side: _Side, hunks: list, steps: tuple = ()) -> tuple:
    """weaken.tests_weakened for the side, keeping the old tests that only changed."""
    changed: list[str] = []
    unread: list[str] = []
    tests = weaken.tests_weakened(side.top, side.base.commit, hunks, side.reruns, steps, changed, unread)
    side.edited_tests, side.unread_tests = tuple(changed), tuple(unread)
    return tests


def _looser_cap(side: _Side) -> str | None:
    """With no test command detected, only a check made looser in an old test is said: the session's own runs are all
    the record has, and they ran the looser check."""
    if side.unsafe is not None or side.failed is not None or side.base.commit is None:
        return None
    hunks = _changes(side)
    tests = tuple(t for t in _tests_judged(side, hunks) if t.tests) if hunks else ()
    return weaken.reason((), tuple(weaken.Named(t, "looser", tests=t.tests) for t in tests), _shown_paths) \
        if tests else None


def _config_cap(side: _Side) -> str | None:
    """Why a re-run that passed cannot reach Done, or None. With the commands detected from the changed tree: the
    session changed a runner-config file (the diff from the base), or there is no base to tell it from. With any
    commands: a runner-config file the base also had changed so it can skip tests, or a Python test file lost tests or
    checks since the base (weaken.py; best-effort, named in the reason)."""
    if side.setting is None or side.unsafe is not None or side.failed is not None:
        return None
    head = side.setting.source == "head"
    if side.base.commit is None:
        return detect_mod.WORDS["capped_no_base"] if head else None
    hunks = _changes(side)
    if hunks is None:
        return detect_mod.WORDS["capped_no_base"] if head else None
    if head:
        changed = detect_mod.config_changed(side.setting.commands, [h.path for h in hunks])
    else:
        # files a runner reads that the base's lines cannot judge (`.npmrc`, `.cargo/config.toml`) count if changed
        runners = detect_mod.detect(detect_mod.BaseTree(side.top, side.base.commit)) + side.setting.commands
        strict = detect_mod.strict_changed(runners, [h.path for h in hunks])
        changed = tuple(dict.fromkeys((*weaken.config_weakened(side.top, side.base.commit, side.setting, hunks),
                                       *weaken.strict_runner_files_weakened(side.top, side.base.commit, strict,
                                                                            hunks))))
    tests = _tests_judged(side, hunks, side.setting.commands)
    tests = tuple(t for t in tests if t not in changed)  # a file already named as config is not named twice
    if head and changed and not tests:
        return detect_mod.WORDS["capped"].format(files=_shown_paths(changed))
    if head and changed:
        also = ", and ".join(weaken.tests_clauses(tests, _shown_paths)).replace("the session", "the session also", 1)
        return detect_mod.WORDS["capped"].format(files=_shown_paths(changed)) + "; " + also
    return weaken.reason(() if head else changed, tests, _shown_paths) if changed or tests else None


def _in_work_tree(repo: Path) -> bool:
    """Whether git calls repo a work tree; True when git cannot say, so only a folder git refuses is set apart."""
    try:
        return inside_work_tree(repo)
    except (GitError, UnsafeRepoConfig):
        return True


def _transcript_exists(config: Path, session_id: str) -> bool:
    """Whether a Claude Code main transcript <config>/projects/*/<id>.jsonl is there (a file, not checked further)."""
    return any(p.is_file() for p in (Path(config) / "projects").glob(f"*/{session_id}.jsonl"))


def _recording(config: Path, session_id: str | None, agent: str, children: dict[str, Path]) -> Path | None:
    """The recorded events file a session is judged from: only for a valid id with no Claude Code transcript, so a
    Claude Code session is always judged from its transcript. None when there is no recording."""
    if session_id is None or session_id.endswith(".jsonl") or not valid_session_id(session_id):
        return None
    if _transcript_exists(config, session_id):
        return None
    recording = recorded_check.recording_for(_out_dir(None, session_id))
    if recording is None:
        return None
    named = recorded_check.agent_of(recording, session_id)
    if agent != CLAUDE and named is not None and named != agent:
        raise UsageError(f"the recording for session {session_id} is {_terminal(named)}'s, not "
                         f"{_terminal(agent)}'s; nothing was checked")
    if children:
        raise UsageError("--child takes a Claude Code transcript, and a recorded session takes none; "
                         "nothing was checked")
    return recording


def _empty_timeline() -> Timeline:
    """The timeline of no session: no events, no agents, no cwd."""
    return Timeline(NO_SESSION, None, None, [], {}, [], {}, None, 0)


def _no_session_text(agent: str) -> tuple[str, str]:
    """What the no-session decision says it could not see, and what to do next, for the agent checked.

    Claude Code's texts are unchanged. For another agent the reader is not witnessed (data/agents.json), so no
    session of it is read at all: the basis is named, and nothing about the session is judged.
    """
    if agent == CLAUDE:
        return _NO_SESSION_SEEN, _NO_SESSION_NEXT
    missing = (f"No {agent} session was read. Nobody has seen the {agent} reader work on a real session.")
    return missing, f"use a {agent} reader once a real session has been read; this check looks at files only"


def without_session(decision: Decision, missing: str, why_not: str | None = None,
                    nxt: str = _NO_SESSION_NEXT) -> Decision:
    """The decision when no session was read: at most Can't tell, with what was not seen said first.

    What the agent was asked and what it said are unknown, so Done and Partly done are refused. A configured re-run
    that fails is still Not done: that needs no session. why_not says why the changed files could not be listed.
    """
    seen = [f"{missing} Affects: every claim. Next: {nxt}."]
    if why_not is not None:
        seen.append(f"The changed files could not be listed: {inline(why_not)}. Affects: every claim.")
    lines = (*seen, *decision.could_not_see)
    if decision.verdict is Verdict.NOT_DONE:
        return dataclasses.replace(decision, could_not_see=lines)
    return Decision(Verdict.CANT_TELL, NO_SESSION_WHY, decision.attention, lines, decision.gaps)


def _out_dir(explicit: Path | None, session_id: str) -> Path:
    """--out, else $XDG_STATE_HOME (when absolute), else ~/.local/state (on Windows %LOCALAPPDATA%, else
    ~\\AppData\\Local); under session-verdict/<session-id>/."""
    if explicit is not None:
        return Path(explicit).absolute()
    state = os.environ.get("XDG_STATE_HOME")
    if state and os.path.isabs(state):
        root = Path(state)
    elif os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        root = Path(local) if local and os.path.isabs(local) else Path.home() / "AppData" / "Local"
    else:
        root = Path.home() / ".local" / "state"
    return root / "session-verdict" / session_id


def _state_split(target: Path) -> tuple[Path, tuple[str, ...]]:
    """(the state root, the folders below it down to the session's own) for a folder made by _out_dir.

    On POSIX the root is the state home and the folders are session-verdict/<id>. On Windows the root is
    session-verdict's own folder, <home>\\session-verdict, which is made private and vetted itself, so the home
    (%LOCALAPPDATA%) may stay writable by others; the folder below it is <id>.
    """
    depth = 1 if os.name == "nt" else 2
    return target.parents[depth - 1], target.parts[-depth:]


def _repo_root(repo: Path) -> Path:
    """The nearest folder at or above repo that holds a .git entry, found without running git; else repo."""
    real = Path(os.path.realpath(repo))
    return next((d for d in (real, *real.parents) if os.path.lexists(d / ".git")), real)


def _repo_key(repo: Path) -> str:
    """A short hash of the repo's top path: what tells one repo's report folder from another's."""
    return hashlib.sha256(os.fsencode(os.path.realpath(_repo_root(repo)))).hexdigest()[:12]


def _report_folder(name: str, repo: Path) -> str:
    """The report folder of a repo other than the one the plain folder belongs to: the name plus the repo's key."""
    return f"{name}-{_repo_key(repo)}"


def _owned_folder(root_fd: int, root: Path, parents: tuple[str, ...], name: str, repo: Path) -> str:
    """The report folder's name for a session or file folder name and a repo, read without making anything.

    The plain name belongs to the first repo checked under it: a marker beside the folder (<name>.repo) holds that
    repo's key, so single-repo reports keep their old paths. A second repo gets _report_folder, and its report never
    overwrites the first. A folder with no marker yet is the plain name; _claim_folder records the claim after the vet.
    """
    key = _repo_key(repo)
    if not os.path.lexists(root.joinpath(*parents)):
        return name  # nothing written under this state root yet, so no repo owns the plain name
    holder = _open_state(root_fd, root, parents)  # the folder exists: opened and vetted, never created here
    try:
        try:
            fd = fsops.open_nofollow(f"{name}.repo", os.O_RDONLY, holder)
        except FileNotFoundError:
            return name
        except OSError:
            return _report_folder(name, repo)  # a link or an unreadable marker belongs to nobody: never reused
        with os.fdopen(fd, "rb") as f:
            owner = f.read(64).decode("ascii", "replace").strip()
        return name if owner == key else _report_folder(name, repo)
    finally:
        os.close(holder)


def _claim_folder(root_fd: int, root: Path, parents: tuple[str, ...], name: str, repo: Path) -> None:
    """Record that the repo owns the plain report folder, when no repo does yet. Called after the state root is vetted."""
    holder = _open_state(root_fd, root, parents)
    try:
        try:
            os.close(fsops.open_nofollow(f"{name}.repo", os.O_RDONLY, holder))
        except FileNotFoundError:
            _write(holder, f"{name}.repo", _repo_key(repo).encode("ascii"))
        except OSError:
            pass  # a link or an unreadable marker: the report folder is then the hashed one, never this one
    finally:
        os.close(holder)


def _refuse_inside(out: Path, repo: Path) -> Path:
    """The output folder resolved; refused inside the repo, where its files would show up as unattributed changes."""
    root = str(_repo_root(repo))
    # realpath alone: links are followed before any `..` is applied, as the file system will when writing
    where = os.path.realpath(out)
    if where == root or where.startswith(root.rstrip(os.sep) + os.sep):
        raise UsageError(f"the output folder {out} is inside the repo {root}; its files would show up as changes "
                         "with no agent record. Pass an --out outside the repo.")
    return Path(where)


def _repo_side(repo: Path, base: str | None, timeline: Timeline, session_id: str | None = None,
               started: str | None = None, rerun: bool = False) -> _Side:
    """Read the repo, its base and setting, and re-run the setting when asked; an unsafe config stops every later
    git call. Without `rerun` nothing the repository holds is executed and no copy of the tree is made."""
    side = _Side(RepoFacts(True, False, None, None, None, ()), repo, BaseInfo(base, None, ()),
                 base_chosen="origin/HEAD" if base is None else "--base")
    try:
        side.facts = repo_facts(repo)
        if not side.facts.is_repo:
            return side
        side.top = Path(git(repo, "rev-parse", "--show-toplevel").rstrip("\n"))
        side.top_known = True
        # a typed --base wins and is never overridden; otherwise the hook's record for this session and repo is read
        recorded = None
        if base is None and session_id is not None:
            from .basefile import read_record

            recorded = read_record(session_id, side.top, repo)
        side.base = dataclasses.replace(resolve_base(side.top, base, timeline.first_timestamp, recorded),
                                        top=str(side.top))
        began = None
        # no commit recorded for this project, and nothing wrong with the record: the session may have made it
        if base is None and (recorded is None or recorded.state == "absent" or recorded.unlisted):
            began = made_by_session(side.top, timeline)
        if began is not None:
            side.base = BaseInfo(None, began[0], (), cloned=began[1], record_state=side.base.record_state,
                                 top=side.base.top)
            side.base_chosen = "cloned"
        elif base is not None and side.base.commit is not None and not side.base.independent:
            side.base_chosen = "--base-ref"
        if side.base.recorded:
            side.base_chosen = "recorded"
        # a refused record (forged, malformed, another session's) is a sign of tampering: no recovery is tried then
        elif began is None and base is None and side.base.record_state == "absent" and not (
                side.base.moved or side.base.unshown or side.base.problems and side.base.commit is None
                and not side.base.unset):
            # a default base whose reflog shows it moved or cannot be shown unchanged, or that was refused (a repointed
            # origin/HEAD), is a sign of tampering: no base is guessed then, and its own lines are shown
            side.base = _recovered(side.base, side.top, timeline, started)
            if side.base.recovered:
                side.base_chosen = "recovered"
        side.setting, side.setting_gap = load_setting(side.top, side.base, side.facts.has_commits,
                                                       timeline.first_timestamp)
        if side.setting is not None and rerun:
            # the failing tests are run again at the base only when the base is one an agent could not have written
            # (the same rule as setting._trusted): a recovered base or a ref could hold a planted conftest.py
            safe = side.base.commit is not None and not side.base.moved and not side.base.unshown and (
                side.base.independent or side.base.recorded)
            try:
                began = epoch(timeline.first_timestamp) if timeline.first_timestamp else None
            except ValueError:
                began = None
            side.reruns, side.copy = rerun_all(side.top, side.setting, side.base.commit if safe else None, began,
                                               tuple(session_installs(timeline.events)))
            # a re-run executes the change's own code, which could have written to the repo's config meanwhile
            key = config_guard(side.top)
            if key is not None:
                raise UnsafeRepoConfig(key)
        elif not rerun:
            # no copy overlays the work tree for a re-run, so the uncommitted paths are read here instead: Done
            # still requires the work committed (design 5.8). git status reads the repo; nothing in it is executed
            side.uncommitted = tuple(path for _letter, path in uncommitted(side.top))
    except UnsafeRepoConfig as exc:
        side.unsafe = exc
    except GitError as exc:
        side.failed = exc
    return side


def _recovered(base: BaseInfo, top: Path, timeline: Timeline, started: str | None) -> BaseInfo:
    """The base recovered from git history when the hook recorded none, or the old base with the reason it was not."""
    from .recover import recover

    found = recover(top, timeline, started)
    if found.commit is None:
        return dataclasses.replace(base, recover_failed=found.reason)
    return BaseInfo(None, found.commit, (), recovered=found.how, record_state=base.record_state,
                    record_reason=base.record_reason, record_note=base.record_note, top=base.top)


def _attribution(side: _Side, timeline: Timeline, judged: Judged) -> Attribution:
    """Changes no agent record explains; none are looked for without commits or once git is stopped."""
    if side.unsafe is not None or side.failed is not None or not side.facts.has_commits:
        return Attribution((), (), None, ())
    try:
        return attribute(side.top, timeline, judged.last_check_time, base=side.base.commit,
                         runners=known_runners(r.name for r in side.reruns), tested_at=judged.tested_at,
                         dirty_at_start=side.base.dirty_at_start, dirty_unknown=side.base.dirty_unknown)
    except UnsafeRepoConfig as exc:
        side.unsafe = exc
    except GitError as exc:
        gap = lookup_failed_gap("attribution_failed",
                                f"The check did not look for changes by others: {untrusted(exc)}.")
        return Attribution((), (), None, (gap,))
    return Attribution((), (), None, ())


def _nothing_changed(side: _Side, timeline: Timeline) -> bool:
    """Whether the work tree matches a base that can be trusted and the record shows no edit, write or commit: a session
    that changed nothing. A base that is a ref the agent could change says nothing about what the session did."""
    base = side.base
    if not (side.facts.has_commits and base.commit is not None and (base.independent or base.recorded)
            and not base.moved and not base.unshown):
        return False
    if not timeline.events or any(_work(event, timeline) for event in timeline.events):
        return False
    return _changes(side) == []


def _trusted_start(base: BaseInfo) -> str | None:
    """The starting commit when the agent could not have chosen it and nothing shows it moved, else None."""
    if base.moved or base.unshown or not (base.independent or base.recorded):
        return None
    return base.commit


def _extra_gaps(side: _Side, timeline: Timeline, judged: Judged, differs: bool,
                attribution: Attribution) -> tuple[Gap, ...]:
    """The unsafe config, submodule work, a moved branch, wrappers not in the record, and global ignore files."""
    gaps = []
    if side.unsafe is None and side.failed is None and side.facts.is_repo:
        try:
            worked = submodule_work(timeline, side.top, gitlinks(side.top))
            gaps += [submodule_gap(worked)] if worked else []
            # design 5.2: a differing cwd also says whether the branch moved after the session ended
            if differs and side.facts.branch and branch_moved(side.top, side.facts.branch, timeline):
                gaps.append(branch_moved_gap(side.facts.branch))
            gaps += changed_after_session(side.top, timeline, attribution)
            gaps += helper_work_gaps(timeline, side.top, side.base.commit)
        except UnsafeRepoConfig as exc:
            side.unsafe = exc
        except GitError as exc:
            side.failed = exc
    if side.unsafe is not None:
        gaps.insert(0, config_gap(side.unsafe))
    elif side.failed is not None:
        gaps.insert(0, git_failed_gap(side.failed))
    # a repo the session did not work in is not judged silently: the verdict is capped, with the reason
    if side.top_known and side.facts.is_repo:
        mismatch = repo_mismatch(timeline, side.top)
        gaps += [mismatch] if mismatch is not None else other_project_gaps(timeline, side.top)
    if _nothing_changed(side, timeline):
        gaps.append(no_change_gap())
    gaps += wrapper_gaps(timeline, judged.judgements, side.top, _trusted_start(side.base))
    gaps += unparsed_shell_gaps(timeline)
    gaps += unread_gaps(timeline)
    gaps += global_ignore_gaps(timeline, global_ignore())
    unread = untracked_unread()
    if unread:
        gaps.append(Gap("untracked_unread", (f"{unread} new file(s) not added to git were too big to read. They count "
                                            "as changed."), (), None))
    return tuple(gaps)


def _unread_gaps(claims: Claims) -> tuple[Gap, ...]:
    """What I could not see: each final-report sentence about tests or checks that was not understood, with its words.
    It touches no claim, so the verdict does not change by it."""
    said = [plain(redact(s if len(s) <= _SENTENCE_SHOWN else f"{s[:_SENTENCE_SHOWN]}...")) for s in claims.unread]
    gaps = [Gap("sentence_not_read", f"I did not understand this sentence about tests or checks, so I did not check "
                f"it: \u201c{s}\u201d.", (), None) for s in said[:_SENTENCES_NAMED]]
    if len(said) > _SENTENCES_NAMED:
        gaps.append(Gap("sentence_not_read", f"{len(said) - _SENTENCES_NAMED} more sentences about tests or checks "
                        "were not understood.", (), None))
    return tuple(gaps)


def _record_display(record: Path, session_id: str) -> str:
    """The record path as the report shows it: the session folder shortened, the home folder as ~."""
    shown = record
    if record.parent.name == session_id:
        shown = record.parent.with_name(short_id("session", session_id)) / record.name
    home = str(Path.home())
    text = str(shown)
    if home not in ("", os.sep) and text.startswith(home.rstrip(os.sep) + os.sep):
        text = "~" + os.sep + text[len(home.rstrip(os.sep)) + 1:]
    return text


def _commits_judged(side: _Side, timeline: Timeline, ledger):
    """(the ledger with commit claims judged on git, whether the report names a commit git does not hold); the
    ledger as it was when git cannot be asked."""
    if ledger is None or ledger.failed or side.unsafe is not None or side.failed is not None \
            or not side.facts.has_commits or side.base.commit is None:
        return ledger, False
    try:
        made = tuple(commits_after(side.top, side.base.commit))

        def exists(sha: str) -> bool:
            return bool(git(side.top, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}", check=False).strip())

        return confirm(ledger, timeline.events, made, exists)
    except (GitError, UnsafeRepoConfig, ValueError, OSError):
        return ledger, False


def _since_base(side: _Side, timeline: Timeline, ledger) -> tuple[tuple[int, ...], tuple[str, ...]]:
    """(the dates of the commits since the base, the files the person ordered written that were never changed); both
    empty when git cannot be asked, so nothing is claimed then."""
    if side.unsafe is not None or side.failed is not None or not side.facts.has_commits or side.base.commit is None:
        return (), ()
    try:
        times = git(side.top, "log", "--no-show-signature", "--format=%ct", f"{side.base.commit}..HEAD").split()
        words = [e for source, e in principal_texts(timeline.events)[0] if not source.startswith("instruction")]
        named = ordered_files(words, file_like)
        unchanged = ()
        if named and ledger is not None and not ledger.failed:
            changed = [h.path for h in hunks_since(side.top, side.base.commit)]
            changed += [f.args["path"] for f in ledger.facts
                        if f.kind in ("write", "delete") and f.ok is not False and f.args.get("path")]
            unchanged = tuple(p for p in named if not any(same_file(c, p) for c in changed))
        return tuple(int(t) for t in times if t.isdigit()), unchanged
    except (GitError, UnsafeRepoConfig, ValueError, OSError):
        return (), ()


def _safety(side: _Side, timeline: Timeline, claims: Claims, ledger) -> Safety:
    """What the session did that touches safety; it reads the ledger's writes and the change, and no verdict reads it."""
    hunks = _changes(side)
    top = side.top if side.facts.is_repo else None

    def old_text(path: str) -> str | None:
        data = show_file(side.top, side.base.commit, path)
        return None if data is None else data.decode("utf-8", "replace")

    def new_text(path: str) -> str | None:
        return read_text(side.top, path)

    facts = ledger.facts if ledger is not None else ()
    return build_safety(timeline.events, facts, claims.final_text, cwd=timeline.cwd, top=top,
                        changes=None if hunks is None else changes_from(hunks), old_text=old_text, new_text=new_text)


def _outcome(side: _Side, timeline: Timeline, claims: Claims, judged: Judged, attribution: Attribution,
             extra: tuple[Gap, ...], differs: bool, session_id: str, in_session: bool, out: Path,
             earlier_ids: tuple[str, ...] = (), rerun: bool = False, repo_named: bool = False) -> Outcome:
    """Decide the verdict and gather everything the report and the record show."""
    no_setting = side.setting_gap is not None and side.setting_gap.code == "no_setting"
    ledger, commit_missing = _commits_judged(side, timeline, claims.ledger)
    prohibitions = build_prohibitions(timeline.events, ledger, timeline.cwd)
    # the asks are read only for a check that has a session; they reach the verdict only through a flag
    asks = _asks(side, out, timeline, ledger) if session_id != NO_SESSION else None
    commit_times, unchanged = _since_base(side, timeline, ledger)
    cap = _cap_reason(side)  # also reads which old tests changed
    history = History(side.top, side.base.commit) if commit_times else None
    decision = decide(history=history, commit_times=commit_times, unchanged_files=unchanged, commit_missing=commit_missing, repo_named=repo_named,
                      judged=judged, attribution=attribution, reruns=side.reruns, copy=side.copy, timeline=timeline,
                      base=side.base, setting=side.setting, setting_gap=side.setting_gap,
                      suggestion=suggest(timeline.events) if no_setting else None, facts=side.facts,
                      cwd_differs=differs, final_claims=len(claims.final),
                      extra_gaps=extra, base_chosen=side.base_chosen, in_session=in_session, earlier_ids=earlier_ids,
                      ledger=ledger, prohibitions=prohibitions, ask_result=asks,
                      cap=cap, rerun_asked=rerun, uncommitted=side.uncommitted, edited_tests=side.edited_tests,
                      unread_tests=side.unread_tests)
    decision = capped_unread(decision, timeline)
    facts = RunFacts(session_id, side.facts.branch, side.facts.head, side.facts.tree, side.base.ref,
                     side.base.commit, "in-session" if in_session else "independently",
                     _record_display(out / "record.json", session_id), side.base_chosen,
                     base_recorded_at=side.base.recorded_at, base_late=side.base.late)
    subagents = sum(1 for a in timeline.agents.values() if a.actor is Actor.SUBAGENT)
    first = read_first(side.top, side.base.commit, side.facts.has_commits) if side.facts.is_repo and \
        side.unsafe is None and side.failed is None else ReadFirst((), unlisted="git was not run on the repo")
    return Outcome(decision, judged.judgements, side.reruns, judged.mismatches, subagents, len(claims.earlier), facts,
                   first, asks=asks, ledger=ledger, prohibitions=prohibitions, commands=source_line(side.setting),
                   safety=_safety(side, timeline, claims, ledger), rerun_asked=rerun, admitted=judged.admitted, edits=_edits(timeline, side.top),
                   uncommitted=_not_committed(side))


def _not_committed(side: _Side) -> tuple[str, ...] | None:
    """The files not committed, as read for the re-run or instead of it; None when git could not say."""
    if side.unsafe is not None or side.failed is not None or not (side.facts.is_repo and side.facts.has_commits):
        return None
    if side.copy is not None:
        return side.copy.uncommitted
    return None if side.reruns else side.uncommitted


def _edits(timeline: Timeline, top: Path) -> tuple[tuple[str, int], ...]:
    """(file, times) for the edits the record shows, a file inside the project named from its top, by name."""
    roots = tuple(dict.fromkeys(str(r).replace("\\", "/").rstrip("/") + "/" for r in (top, os.path.realpath(top))))
    home = str(Path.home()).replace("\\", "/").rstrip("/") + "/"
    times: Counter = Counter()
    for event in timeline.events:
        if event.kind is not Kind.EDIT or event.status is Status.FAILED:
            continue
        path = str(event.detail.get("path") or "")
        if not path:
            continue
        slashed = path.replace("\\", "/")
        inside = next((slashed[len(r):] for r in roots if slashed.startswith(r)), None)
        if inside is None and len(home) > 1 and slashed.startswith(home):
            inside = "~/" + slashed[len(home):]
        times[path if inside is None else inside] += 1
    return tuple(sorted(times.items()))


def _vet_state(root: Path, parts: tuple[str, ...]) -> None:
    """Refuse a state folder below root that exists as a link or belongs to someone else; nothing is made."""
    here = Path(os.path.realpath(root))
    for part in parts:
        here = here / part
        try:
            info = os.lstat(here)
        except FileNotFoundError:
            return
        _vet(info, here)


def _vet(info: os.stat_result, path: Path, fd: int | None = None) -> None:
    """Refuse a folder that is a link (on Windows, any reparse point), is owned by another user or, elsewhere, can be
    written by others or by a group that is not the user's.

    On Windows the owner is read from the open descriptor `fd`, or from the path when there is none; when it cannot
    be read the folder is refused.
    """
    if fsops.is_link(info):
        raise UsageError(f"the state folder {path} is a symlink; nothing was written")
    if os.name == "nt":
        if not fsops.owned_by_me(path if fd is None else fd):
            raise UsageError(f"the state folder {path} is not owned by you, or its owner could not be read; "
                             "nothing was written")
        if fd is not None:
            # as for the root: a write right given to a SID outside the user and the allow-list refuses the folder
            from . import winfs
            why = winfs.writable_by_others(fd)
            if why:
                raise UsageError(f"the state folder {path} can be written by others or by a group that is not yours "
                                 f"({why}); nothing was written")
    elif hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise UsageError(f"the state folder {path} is not owned by you; nothing was written")
    elif stat.S_ISDIR(info.st_mode) and (info.st_mode & 0o002 or (info.st_mode & 0o020 and not (
            not hasattr(os, "getgid") or info.st_gid == os.getgid()))):
        # as the root is: a folder others can write to lets them rename or replace what is written in it
        raise UsageError(f"the state folder {path} can be written by others or by a group that is not yours "
                         "(chmod go-w it); nothing was written")


def _open_state_root(state_home: Path, repo: Path) -> int:
    """Open the state root once and return its descriptor; every later open is relative to it.

    A link is fine in an ancestor of the root (~/.local), refused at the root itself; the resolved root must not lie
    inside the judged repo and must be owned by the user, writable by not others, and by a group only when it is the
    user's own. On Windows the root is session-verdict's own folder: when it is not there it is made private, with its
    access list set at creation; when it is there it is vetted as it stands and never repaired.
    """
    name = state_home.name
    if not name:
        raise UsageError(f"the state folder {state_home} is not a usable folder; nothing was written")
    where = Path(os.path.realpath(state_home.parent)) / name
    _refuse_inside_repo(where, repo)
    if _home_is_link(state_home.parent):
        raise UsageError(f"the state folder {state_home.parent} is a symlink; nothing was written")
    try:
        if fsops.is_link(os.lstat(where)):
            raise UsageError(f"the state folder {where} is a symlink; nothing was written")
    except FileNotFoundError:
        _make_root(where)
    try:
        fd = fsops.open_dir(where)
    except OSError as exc:
        raise UsageError(f"the state folder {where} is a symlink or cannot be opened; nothing was written") from exc
    try:
        _vet_root(fd, where)
        _recheck_root(fd, where, repo)
    except UsageError:
        os.close(fd)
        raise
    return fd


_DELETE_IT = "delete that folder so session-verdict can create it privately"


def _home_is_link(home: Path) -> bool:
    """Windows only: whether the state home itself (%LOCALAPPDATA%, $XDG_STATE_HOME) is a link or reparse point. The
    root moved below it, but a link there is refused as it was when the home was the root; a link further up is fine."""
    if os.name != "nt":
        return False
    try:
        return fsops.is_link(os.lstat(home))
    except OSError:
        return False


def _make_root(where: Path) -> None:
    """Make the state root, and its missing parents the ordinary way. On Windows the root itself is made private by
    the creating call; a folder that appeared meanwhile (another process, or a planted one) is left as it is and
    vetted by the caller, so a lost race is a refusal or a use of the winner's folder, never a repair."""
    if os.name != "nt":
        where.mkdir(parents=True, exist_ok=True, mode=0o700)
        return
    where.parent.mkdir(parents=True, exist_ok=True)
    try:
        fsops.make_private_dir(where)
    except FileExistsError:
        pass


def _vet_root(fd: int, where: Path) -> None:
    """Refuse an open root owned by someone else, writable by others, or writable by a group that is not the user's."""
    info = os.fstat(fd)
    if os.name == "nt":
        # mode bits mean nothing here: the owner is checked, then the access list for a write right given to a SID
        # outside the user and the allow-list (data/windows_acl.json)
        if not fsops.owned_by_me(fd):
            raise UsageError(f"the state folder {where} is not owned by you, or its owner could not be read; "
                             f"{_DELETE_IT}; nothing was written")
        from . import winfs
        why = winfs.writable_by_others(fd)
        if why:
            raise UsageError(f"the state folder {where} can be written by others or by a group that is not yours "
                             f"({why}); {_DELETE_IT}; nothing was written")
        return
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise UsageError(f"the state folder {where} is not owned by you; nothing was written")
    own_group = not hasattr(os, "getgid") or info.st_gid == os.getgid()
    if info.st_mode & 0o002 or (info.st_mode & 0o020 and not own_group):
        raise UsageError(f"the state folder {where} can be written by others or by a group that is not yours "
                         "(chmod go-w it); nothing was written")


def _recheck_root(fd: int, where: Path, repo: Path) -> None:
    """Refuse when the open descriptor is no longer the resolved path (a swap between the check and the open)."""
    if os.name == "nt":
        try:
            opened = fsops.final_path(fd)
            again = fsops.open_dir(where)  # the final path of the name too, so a short 8.3 name still matches
            try:
                expected = fsops.final_path(again)
            finally:
                os.close(again)
        except OSError as exc:
            raise UsageError(f"the state folder {where} could not be confirmed after it was opened; "
                             "nothing was written") from exc
        if os.path.normcase(opened) != os.path.normcase(expected):
            raise UsageError(f"the state folder {where} changed while it was opened (now {opened}); "
                             "nothing was written")
        _refuse_inside_repo(Path(opened), repo)
        return
    proc = f"/proc/self/fd/{fd}"
    if os.path.exists(proc):
        opened = os.path.realpath(proc)
        if opened != str(where):
            raise UsageError(f"the state folder {where} changed while it was opened (now {opened}); "
                             "nothing was written")
        _refuse_inside_repo(Path(opened), repo)
        return
    try:
        now = os.stat(where)
    except OSError as exc:
        raise UsageError(f"the state folder {where} changed while it was opened; nothing was written") from exc
    mine = os.fstat(fd)
    if (now.st_dev, now.st_ino) != (mine.st_dev, mine.st_ino):
        raise UsageError(f"the state folder {where} changed while it was opened; nothing was written")


def _refuse_inside_repo(where: Path, repo: Path) -> None:
    """Refuse a resolved state root inside the judged repo or the folder it was given as."""
    here = os.path.normcase(str(where))
    for root in {str(_repo_root(repo)), os.path.realpath(repo)}:
        low = os.path.normcase(root)
        if here == low or here.startswith(low.rstrip(os.sep) + os.sep):
            raise UsageError(f"the state folder {where} is inside the repo {root}; nothing was written. "
                             "Point XDG_STATE_HOME outside the repo.")


def _open_out(out: Path) -> int:
    """A directory descriptor for an explicit --out folder, made 0700 if new, never through a final link."""
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    return fsops.open_dir(out)


def _open_state(root_fd: int, shown: Path, parts: tuple[str, ...]) -> int:
    """The session's state folder, below the open root: made 0700 one folder at a time, never through a link."""
    fd, here = os.dup(root_fd), shown
    for part in parts:
        here = here / part
        try:
            fsops.mkdir_at(part, 0o700, fd)
        except FileExistsError:
            pass
        try:
            nxt = fsops.open_dir(part, fd)
        except OSError as exc:
            os.close(fd)
            raise UsageError(f"the state folder {here} is a symlink or cannot be opened; nothing was written") from exc
        os.close(fd)
        fd = nxt
        try:
            _vet(os.fstat(fd), here, fd)
        except UsageError:
            os.close(fd)
            raise
    return fd


def _probe_folder(fd: int, shown: Path) -> None:
    """Close the opened report folder, after refusing it when this user cannot write in it (POSIX; elsewhere the
    write itself says so, and main turns that into one line)."""
    try:
        if os.access in os.supports_dir_fd and not os.access(".", os.W_OK | os.X_OK, dir_fd=fd):
            raise UsageError(f"could not write the report in {shown}: Permission denied; nothing was written")
    finally:
        os.close(fd)


def _write(folder: int, name: str, data: bytes) -> None:
    """Replace name in the folder with data; a link or file already there is removed first, never followed."""
    for attempt in range(_WRITE_TRIES):
        try:
            fsops.unlink_at(name, folder)
        except FileNotFoundError:
            pass
        try:
            fd = fsops.create_new(name, 0o600, folder)
            break
        except FileExistsError:  # another check of the same session wrote it in between
            if attempt == _WRITE_TRIES - 1:
                raise
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def _terminal(text: str) -> str:
    """Untrusted text for a terminal: every control character shown as \\xNN, never sent raw."""
    return inline(text)


def _why_line(why: str) -> str:
    """The reason as one terminal line: the report's own handling of untrusted text (invisible characters dropped,
    secrets redacted), then every control character, a newline included, shown as \\xNN."""
    return controls(escape(untrusted(_cap(why))))


def _list(config: Path, repo: Path) -> None:
    """Print the sessions whose records name repo as their cwd, oldest first, then the other agents' sessions."""
    found = list_candidates(config, repo)
    others = [r for r in sessions.discover(repo, config) if r.agent != CLAUDE]
    if not found and not others:
        print(f"No sessions found for {_terminal(str(repo))} under {_terminal(str(config / 'projects'))}.")
        print("A session that ran in a git worktree needs --repo <worktree path> or a transcript file path. "
              "Claude Code deletes transcripts after 30 days by default (cleanupPeriodDays).")
        return
    print(f"Sessions for {_terminal(str(repo))}, oldest first:")
    if not found:
        print(f"None under {_terminal(str(config / 'projects'))}.")
    for c in found:
        prompt = _terminal(quote(escape(untrusted(c.first_prompt))))
        again = f"  (continues {', '.join(c.continues)})" if c.continues else ""
        print(f"{c.session_id}  {_terminal(untrusted(c.first_timestamp)) or '-'}  {prompt}{again}")
    if others:
        print("Other agents' sessions (check one with `check --pick`, `check --last`, or `check --agent NAME "
              "--session <file>`):")
        for row in others:
            print(_row_line(None, row))


def _children(values: list[str]) -> dict[str, Path]:
    """The --child ID=FILE mappings, each id once, each file an existing regular file."""
    children: dict[str, Path] = {}
    for value in values:
        child, sep, file = value.partition("=")
        if not sep or not child or not file:
            raise UsageError(f"--child takes ID=FILE, not {value!r}")
        if not valid_session_id(child):
            raise UsageError(f"not a valid child id: {child!r}")
        if child in children:
            raise UsageError(f"--child {child} is given more than once")
        if not Path(file).is_file():
            raise UsageError(f"--child {child}: not a file: {file}")
        children[child] = Path(file)
    return children


def _parser() -> argparse.ArgumentParser:
    """The command line's grammar."""
    parser = argparse.ArgumentParser(prog="session-verdict", description="Judge whether a session's work was done.")
    parser.add_argument("--version", action="version", version=f"session-verdict {__version__}")
    commands = parser.add_subparsers(dest="command")
    run = commands.add_parser("check", help="check one session's work and write its report "
                                            "(inside a session, run `check --in-session`)")
    run.add_argument("--session", metavar="ID",
                     help="for auditing another session: a session id, or the path of a transcript file named "
                          "<id>.jsonl; without it, the candidates are listed")
    run.add_argument("--repo", metavar="DIR",
                     help="for auditing another session: the repo to check (default: the current folder)")
    run.add_argument("--last", action="store_true",
                     help="check the repo's most recently written past session, of any agent whose transcript place "
                          "is known (see `list`)")
    run.add_argument("--pick", action="store_true",
                     help="list the repo's past sessions, read the number of one from the terminal, and check it")
    run.add_argument("--base", metavar="SHA",
                     help="for auditing another session: a commit id taken before the session: the only independent "
                          "base, and it wins over the hook's record. Without it the base the plugin's hook recorded "
                          "for the session is used, labelled not independent. A ref name (a branch, HEAD) or the default "
                          "origin/HEAD is accepted but is a ref the agent could change: it is labelled not independent "
                          "and the repo's own files are not read from it")
    run.add_argument("--child", metavar="ID=FILE", action="append", default=[],
                     help="for auditing another session: an exported child-session transcript and the child id it "
                          "belongs to")
    run.add_argument("--out", metavar="DIR",
                     help="for auditing another session: where the outputs go; never inside the repo")
    run.add_argument("--config-dir", metavar="DIR",
                     help="for auditing another session: the Claude Code config folder (default: ~/.claude)")
    run.add_argument("--in-session", action="store_true",
                     help="check the running session from inside it, the way to run it (it prints the same four lines)")
    run.add_argument("--rerun", action="store_true",
                     help="re-run the configured test commands in a copy of the repository, as earlier versions did "
                          "by default. Without it nothing the repository holds is executed, no copy of the tree is "
                          "made, and the judgement rests on the session's own record")
    run.add_argument("--agent", metavar="NAME", default=CLAUDE,
                     help="the agent whose session is checked: a name from data/agents.json (default claude_code). "
                          "An agent whose reader is not witnessed is checked without its session: at most Can't tell")
    last = commands.add_parser("verdict", help="the default when no command is given: check the last Claude Code "
                                               "session of this repo and print a short verdict; the exit code is 0 "
                                               "for Done, 3 Partly done, 4 Not done, 5 Can't tell")
    last.add_argument("--repo", metavar="DIR", help="the repo (default: the current folder)")
    last.add_argument("--config-dir", metavar="DIR", help="the Claude Code config folder (default: the usual one)")
    last.add_argument("--base", metavar="SHA", help="as for check: a commit id taken before the session")
    last.add_argument("--out", metavar="DIR", help="as for check: where the outputs go; never inside the repo")
    last.add_argument("--rerun", action="store_true", help="as for check: re-run the configured test commands in a "
                                                          "copy of the repository")
    last.add_argument("--agent", metavar="NAME", default=CLAUDE,
                      help="the agent (default claude_code); only Claude Code's last session is found without being "
                           "named: for another agent use `check --agent NAME --session <path>`")
    commands.add_parser("record-base", help="for the plugin's SessionStart hook: record the repo's HEAD from the hook "
                                            "input on stdin (--agent NAME names the agent instead of "
                                            "guessing it from the payload); prints nothing and exits 0")
    commands.add_parser("record-event", help="for another agent's tool hook: record one tool event from the hook input "
                                             "on stdin; prints nothing and exits 0")
    where = commands.add_parser("asks-path", help="print the folder `check --in-session` reads asks.json from for the "
                                                  "running session, making it private when it is missing")
    where.add_argument("--agent", metavar="NAME", default=CLAUDE,
                       help="the agent whose session is running (default claude_code)")
    show = commands.add_parser("list", help="for auditing another session: list the past sessions of a repo, of every "
                                            "agent whose transcript place is known")
    show.add_argument("--repo", metavar="DIR", help="the repo (default: the current folder)")
    show.add_argument("--config-dir", metavar="DIR", help="the Claude Code config folder (default: ~/.claude)")
    return parser


def _agent_record(name: str) -> dict:
    """The agent's record in data/agents.json; a name the list does not hold is refused in one line."""
    if name not in agents():
        raise UsageError(f'agent "{_terminal(str(name)[:40])}" is not supported')
    return agent_info(name)


def _in_session_id(agent: str, info: dict, repo: Path) -> str:
    """The session --in-session checks. The env var the agent's record names; for an agent with none, the one
    session whose recorded base (in the state folder) holds this repo and was written by this agent. A base another
    agent wrote is never taken. Zero or several is refused, never picked."""
    env = info["session_id_env"]
    if env is not None:
        session_id = os.environ.get(env)
        if not session_id:
            who = "Claude Code" if agent == CLAUDE else agent
            raise UsageError(f"--in-session needs {env}, which {who} sets in a session")
        if agent != CLAUDE and not valid_session_id(session_id):
            raise UsageError("not a valid session id")
        return session_id
    found = _recorded_sessions(repo, agent)
    shown = _terminal(str(_repo_root(repo)))
    if not found:
        raise UsageError(f"--in-session cannot find a {agent} session for {shown}: no base recorded for that repo was "
                         f"written by {agent}, so nothing was checked. Check a {agent} session from a terminal with "
                         f"check --agent {agent} --session <its id or file>")
    if len(found) > 1:
        raise UsageError(f"--in-session found {len(found)} {agent} sessions recorded for {shown}; nothing was "
                         "checked. Pass one with --session <id>")
    return found[0]


def _record_agent(name: str, repo: Path) -> str | None:
    """The agent a recorded base says wrote it (Claude Code when it names none), or None when the file cannot be read
    again as a plain file of the fixed shape. Called only for a record read_record has already found."""
    from .basefile import BASE_NAME, MAX_FILE, _open_record, _parse

    try:
        folder, _why, _shown = _open_record(name, repo)
        if folder is None:
            return None
        try:
            fd = fsops.open_nofollow(BASE_NAME, os.O_RDONLY | fsops.NONBLOCK, folder)
        finally:
            os.close(folder)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            data = os.read(fd, MAX_FILE + 1)
        finally:
            os.close(fd)
    except OSError:
        return None
    body, _ = _parse(data, name)
    return None if body is None else body.get("agent", CLAUDE)


def _recorded_sessions(repo: Path, agent: str) -> list[str]:
    """The session ids whose base.json in the state folder holds an entry for repo and was written by `agent`. Each is
    vetted by basefile's read_record (a plain file of the user's own, the fixed shape, the repo's top); nothing is made
    or changed. A record that names no agent was written by Claude Code, so it is never an answer for another agent."""
    from .basefile import read_record

    folder = _out_dir(None, NO_SESSION).parent
    try:
        if fsops.is_link(os.lstat(folder)):
            return []
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    top = _repo_root(repo)
    return [name for name in names if valid_session_id(name) and read_record(name, top, repo).state == "found"
            and _record_agent(name, repo) == agent]


def _top_of(folder: Path) -> Path:
    """The folder a command was run in, or the nearest one above it that holds a .git entry, found without git: a
    skill command needs no `cd` to the top of the repo."""
    folder = folder.absolute()
    return next((d for d in (folder, *folder.parents) if os.path.lexists(d / ".git")), folder)


def _asks_path(args: argparse.Namespace) -> int:
    """asks-path: print the folder `check --in-session` reads asks.json from, made and vetted the way check does."""
    info = _agent_record(args.agent)
    repo = _top_of(Path.cwd())
    session_id = _in_session_id(args.agent, info, repo)
    if not valid_session_id(session_id):
        raise UsageError("not a valid session id")
    root, parts = _state_split(_out_dir(None, session_id))
    root_fd = _open_state_root(root, repo)
    try:
        target = _out_dir(None, _owned_folder(root_fd, root, parts[:-1], session_id, repo))
        root = _state_split(target)
        _vet_state(*root)
        out = _refuse_inside(target, repo)
        os.close(_open_state(root_fd, *root))
    finally:
        os.close(root_fd)
    print(out)
    return 0


def _run_check(args: argparse.Namespace) -> int:
    """The check command: resolve the session and the repo, check, and print the result."""
    info = _agent_record(args.agent)
    config = config_dir(args.config_dir)
    repo = Path(args.repo) if args.repo is not None else _top_of(Path.cwd())
    session_id = args.session
    if args.in_session:
        if args.session is not None or args.repo is not None:
            raise UsageError("--in-session checks the running session in the current folder; it takes no "
                             "--session or --repo")
        session_id = _in_session_id(args.agent, info, repo)
    children = _children(args.child)
    if not repo.is_dir():
        raise UsageError(f"the repo is not a folder: {repo}")
    out_dir = Path(args.out) if args.out is not None else None
    if args.agent != CLAUDE:
        # a refusal below stops the check too, so the earlier page is withdrawn here already
        with _OldPages(_page_folders(session_id), repo.absolute(), out_dir):
            return _run_vendor(args, info, repo, config, out_dir, session_id, children)
    return _run_claude(args, repo, config, out_dir, session_id, children)


def _run_vendor(args: argparse.Namespace, info: dict, repo: Path, config: Path, out_dir: Path | None,
                session_id: str | None, children: dict[str, Path]) -> int:
    """`check` of another agent's session: its file or folder, or what its hooks recorded."""
    source = _vendor_source(args.agent, args.session, repo)
    if source is not None:
        if children:
            raise UsageError("--child takes a Claude Code transcript, and another agent's session takes none; "
                             "nothing was checked")
        # a session file or folder of an agent that has a reader is read by it, whatever the allow-list says of
        # the format's witnessing: the report names what was read
        return _print_result(check(session_id=args.session, repo=repo, base=args.base, children=children,
                                   out_dir=out_dir, config=config, in_session=False, agent=args.agent,
                                   source=source, rerun=args.rerun, repo_named=args.repo is not None))
    if session_id is not None and not valid_session_id(session_id):
        raise UsageError("not a valid session id")
    if info["witnessed"]:
        raise UsageError(f'no session reader is built for agent "{args.agent}" yet; nothing was checked')
    if args.session is not None and _recording(config, session_id, args.agent, children) is None \
            and not _transcript_exists(config, session_id):
        raise UsageError(f"no {args.agent} session was recorded: the session-verdict plugin's hooks were not "
                         "running for it, so nothing was recorded")
    result = check(session_id=session_id, repo=repo, base=args.base, children=children, out_dir=out_dir,
                   config=config, in_session=args.in_session, agent=args.agent, rerun=args.rerun, repo_named=args.repo is not None)
    return _print_result(result)


def _run_claude(args: argparse.Namespace, repo: Path, config: Path, out_dir: Path | None, session_id: str | None,
                children: dict[str, Path]) -> int:
    """`check` of a Claude Code session."""
    if args.last or args.pick:
        return _run_chosen(args, config, repo, out_dir)
    if session_id is None and list_candidates(config, repo.absolute()):
        _list(config, repo.absolute())
        print("No session was checked: pass one with --session <id>.")
        return 2
    result = check(session_id=session_id, repo=repo, base=args.base, children=children, out_dir=out_dir,
                   config=config, in_session=args.in_session, rerun=args.rerun, repo_named=args.repo is not None)
    return _print_result(result)


def _row_line(n: int | None, row: sessions.Row) -> str:
    """One listed session: its number when picked from, agent, start (or that none is recorded), folder, first prompt."""
    when = _terminal(untrusted(row.started)) if row.started else "time not recorded"
    prompt = _terminal(quote(escape(untrusted(row.prompt)))) if row.prompt else "(no prompt found)"
    where = _terminal(untrusted(row.folder)) or "-"
    head = f"{n}. " if n is not None else ""
    return f"{head}{row.agent}  {row.session_id}  {when}  {where}  {prompt}"


def _run_chosen(args: argparse.Namespace, config: Path, repo: Path, out_dir: Path | None) -> int:
    """`check --last` and `check --pick`: choose one past session of the repo, say which, and check it as named."""
    if args.last and args.pick:
        raise UsageError("--last and --pick are two ways to choose a session; pass one")
    if args.session is not None or args.in_session or args.agent != CLAUDE:
        raise UsageError("--last and --pick choose the session (and its agent) themselves; they take no --session, "
                         "--in-session or --agent")
    rows = sessions.discover(repo.absolute(), config)
    if not rows:
        raise UsageError(f"no past session found for {_terminal(str(repo))}; nothing was checked. Looked in "
                         f"{_terminal(str(config / 'projects'))} and the other agents' known transcript places")
    if args.last:
        row = sessions.last(rows)
    else:
        for n, candidate in enumerate(rows, 1):
            print(_row_line(n, candidate))
        print(f"Number of the session to check (1-{len(rows)}): ", end="", flush=True)
        answer = sys.stdin.readline().strip()
        if not answer.isdigit() or not 1 <= int(answer) <= len(rows):
            raise UsageError(f"not a session number: {_terminal(answer[:20])!r}; nothing was checked")
        row = rows[int(answer) - 1]
    print(f"Checking {_row_line(None, row)}")
    if row.agent == CLAUDE:
        result = check(session_id=row.session_id, repo=repo, base=args.base, children={}, out_dir=out_dir,
                       config=config, in_session=False, rerun=args.rerun, repo_named=args.repo is not None)
    else:
        result = check(session_id=str(row.source), repo=repo, base=args.base, children={}, out_dir=out_dir,
                       config=config, in_session=False, agent=row.agent, source=row.source, rerun=args.rerun, repo_named=args.repo is not None)
    return _print_result(result)


def _run_last(args: argparse.Namespace) -> int:
    """The terminal verdict: find the repo's last Claude Code session, check it as `check --session <id>` would, and
    print a short summary. Nothing is guessed: with no session found nothing is judged, and the session chosen is named."""
    _agent_record(args.agent)
    if args.agent != CLAUDE:
        raise UsageError(f"the last session is found only for Claude Code; for {_terminal(args.agent)} pass its "
                         f"session file: check --agent {_terminal(args.agent)} --session <path>")
    config = config_dir(args.config_dir)
    repo = Path(args.repo) if args.repo is not None else _top_of(Path.cwd())
    if not repo.is_dir():
        raise UsageError(f"the repo is not a folder: {repo}")
    last = latest_candidate(config, repo.absolute())
    if last is None:
        raise UsageError(f"no Claude Code session found for {_terminal(str(repo))} under "
                         f"{_terminal(str(config / 'projects'))}; nothing was checked. A session that ran in a git "
                         "worktree needs --repo <worktree path>, and Claude Code deletes transcripts after 30 days "
                         "by default (cleanupPeriodDays)")
    chosen, total = last
    # the session is named before the check runs, so a check that fails still says which session it tried
    started = _terminal(untrusted(chosen.first_timestamp)) or "unknown time"
    prompt = _terminal(quote(escape(untrusted(chosen.first_prompt))))
    print(f"Session: {chosen.session_id}, started {started}, first asked {prompt}", flush=True)
    if total > 1:
        print(f"This is the newest of {total} sessions for this repo; `check --session <id>` checks another "
              "(`list` shows them).", flush=True)
    result = check(session_id=chosen.session_id, repo=repo, base=args.base, children={},
                   out_dir=Path(args.out) if args.out is not None else None, config=config, in_session=False,
                   rerun=args.rerun, repo_named=args.repo is not None)
    print(f"Session verdict: {result.verdict.value}")
    print(f"Why: {_why_line(result.why)}")
    if result.activity is not None:
        print(result.activity)
    if result.safety is not None:
        print(result.safety)
    print(f"Report (HTML): {result.report_path}")
    print(f"SHA-256: {result.sha256}")
    print(MADE_BY)
    return VERDICT_EXIT[result.verdict]


def _vendor_source(agent: str, session_id: str | None, repo: Path) -> Path | None:
    """The file or folder --session names for an agent that has a reader; None for an id, or an agent with no reader."""
    if session_id is None or not vendor_check.has_reader(agent):
        return None
    return vendor_check.find_source(session_id, tuple({str(_repo_root(repo)), os.path.realpath(repo), str(repo)}))


def _print_result(result: CheckResult) -> int:
    """The lines a check prints; the Actions line only when an action row exists."""
    print(f"Session verdict: {result.verdict.value}")
    print(f"Why: {_why_line(result.why)}")
    if result.activity is not None:
        print(result.activity)
    if result.safety is not None:
        print(result.safety)
    print(f"Report: {result.report_path}")
    print(f"SHA-256: {result.sha256}")
    print(MADE_BY)
    return 0


def _utf8_streams() -> None:
    """On Windows, print as UTF-8 when a stream uses another code page (a pipe does), replacing what it cannot hold.

    A report holds text from the transcript and the repo, which can be any Unicode; a cp1252 pipe would otherwise stop
    the run with UnicodeEncodeError after the verdict was written. POSIX streams are left as they are.
    """
    if os.name != "nt":
        return
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
        if encoding != "utf-8" and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    """Run the command line; 0 when a verdict was written, 1 when git failed before one was, 2 for usage errors.

    `verdict` (the default with no arguments) exits 0 for Done only: see VERDICT_EXIT.
    """
    argv = sys.argv[1:] if argv is None else argv
    argv = ["verdict"] if not argv else argv  # no arguments: the terminal verdict of the last session
    _utf8_streams()
    if argv[:1] == ["record-base"]:
        # a hook must exit 0 and print nothing on every path, a bad argument or a failed import included
        try:
            from .basefile import run

            return run(args=argv[1:])
        except BaseException:  # noqa: BLE001
            return 0
    if argv[:1] == ["record-event"]:
        # the same silent route as record-base: a hook exits 0 and prints nothing on every path
        try:
            from .recorder import run as record_event

            return record_event(argv[1:])
        except BaseException:  # noqa: BLE001
            return 0
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    try:
        if args.command == "check":
            return _run_check(args)
        if args.command == "verdict":
            return _run_last(args)
        if args.command == "asks-path":
            return _asks_path(args)
        if args.command == "list":
            repo = Path(args.repo) if args.repo is not None else _top_of(Path.cwd())
            if not repo.is_dir():
                raise UsageError(f"the repo is not a folder: {repo}")
            _list(config_dir(args.config_dir), repo.absolute())
            return 0
    except (UsageError, LocateError, GitTooOld) as exc:
        print(f"session-verdict: {exc}", file=sys.stderr)
        return 2
    except GitError as exc:
        print(f"session-verdict: git failed: {_terminal(str(exc))}", file=sys.stderr)
        return 1
    except OSError as exc:
        # a file-system error (an unwritable or missing folder, --out naming a file) is one line, never a traceback
        where = f" {_terminal(str(exc.filename))}" if exc.filename else ""
        print(f"session-verdict: a file operation failed:{where} {_terminal(exc.strerror or type(exc).__name__)}; "
              "the report may not have been written", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - a fault of ours is told as one, never as a verdict or a traceback
        return _fault(args.command, exc)
    parser.print_usage(sys.stderr)
    return 2


def _fault(command: str, exc: Exception) -> int:
    """Say that the check stopped on a fault of its own: Can't tell, never Done; the exit is Can't tell's or 1."""
    print(f"Session verdict: {Verdict.CANT_TELL.value}\n"
          f"Why: Session verdict stopped on a fault of its own ({type(exc).__name__}), not a fault in the session.\n"
          f"No report was written. Please report it: {ISSUES}")
    return VERDICT_EXIT[Verdict.CANT_TELL] if command == "verdict" else 1
