"""Decide the verdict from the judged claims, the re-runs and the attribution, and say why and what was not seen."""
from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import records, verdict_effects
from .actions import same_file
from .added_tests import TOPIC as NEW_TEST
from .attribution import NOTE_CODES, Attribution
from .claims import _stateless
from .commit_held import History, held, named_things
from .commit_rules import (
    CommitWords,
    commit_words,
    committed_after,
    committed_window,
    said_committed,
    words_lost,
)
from .gitrepo import BaseInfo, CloneTimeout, GitError, GitOutputTooLarge, RepoFacts, UnsafeRepoConfig
from .judge import PART_OF_FAILED_RUN, RERUN_REASONS, Admitted, Judged
from .judge_holds import HOLD_CODES
from .judge_rerun import MOVED, MOVED_SAID, NOT_HELD, NOT_RERUN, STASHED, STASHED_SAID
from .judge_text import _quoted_counts
from .model import Actor, Gap, Judgement, Kind, Level, Mismatch, RerunResult, Timeline, Verdict
from .prohibitions import file_like, lowers_verdict, negating, principal_texts, sentences
from .rerun import SETUP, CopyInfo
from .setting import Setting
from .text import controls, escape, inline, plain, quote, redact, scrub, short_id, unmark

if TYPE_CHECKING:
    from .actions import Ledger
    from .prohibitions import Prohibitions
    from .verdict_effects import AskResult

_EVERY = ("every",)
NO_RESULTS = "cursor_no_tool_results"  # cursor_transcript.NO_RESULTS, named here so verdict need not import a reader
_RERUNS = ("reruns",)
# the Why line is one short sentence: text from the repo or the transcript that reaches it is cut here
MAX_WHY = 800
_PASS_SHA = "pass `--base <sha>` yourself, using a commit taken before the session"
_SHOWN_PATHS = 10
_PASSED_STEP = "passed_in_session_fails_now_step="
_CLAIMED_LINE = "claimed_pass_over_failed_run_line="
_SHORT_COUNT = "count_contradicted="
_DIFFERS_COUNT = "count_differs="
_CHILD_ID = "child_id="
_AGENT_ID = "agent_id="
# subagent gaps whose record was never read, so a claim relayed from that subagent rests on them
_UNREAD_AGENT = frozenset({"subagent_record_missing", "unlinked_subagent"})
# gaps whose own Partly done reason comes after "a gap in the record touches a final claim"
# (one_line_kept and count_not_checked are plain notes on what the record does not speak against: they lower nothing)
_OWN_REASON = frozenset({"uncommitted_included", "unattributed", "script_named", "base_dependent", "one_line_kept",
                         "count_not_checked"})
# gaps about a session run's evidence; a claim whose level the re-run settled no longer rests on that run
_SESSION_RUN = frozenset({"background_no_result", "truncated_output", "could_not_run", "wrapper_not_in_record",
                          "one_line_kept"})
# gaps for transcript text that was skipped or refused: it could hold a correction, so the verdict stops at Can't tell
_UNREAD_FILE = frozenset({"file_refused", "oversize_lines", "record_cap", "unreadable_cap"})
_SETTING_CODES = frozenset({"no_setting", "invalid_setting", "no_base"})
# the start of the repo problem gitrepo.repo_facts gives for a `.git` entry this user cannot read
UNREADABLE_GIT = "git could not read the .git entry"
DONE_WHY = "every claim the agent made is confirmed, and the work is committed."
DONE_WHY_NO_RERUN = ("the session record backs every final claim, the work is committed, and nothing ran again")
_NOTHING_KNOWN = CommitWords()  # nothing read of the person's words: uncommitted work lowers
DONE_WHY_NOT_ASKED = "the session record backs every final claim; the tests did not run again."
UNBORN_WHY = "the project has no commit yet, so what changed after the work cannot be checked."
# claims about a check that is no test run: a project with no test command takes nothing from them
_NOT_TESTS = frozenset({"lint", "typecheck", "build"})
# the lines a repo without a commit brings with it
_UNBORN_CODES = frozenset({"repo_problem", "base_problem", "no_base"})
_GAP_WHY = "nothing failed, but a gap in the record touches a final claim."
NOT_COMMITTED = "Not committed."
NOT_COMMITTED_ASKED = "Not committed, as you asked."
SAID_COMMITTED_WHY = "the agent said it committed, and no commit is on record."
_SCRIPTED = "The session ran a command that can write files, and the check could not read what it did."
MISSING_COMMIT_WHY = "the final report names a commit that git does not hold."
BAN_COMMIT_WHY = "you told the agent not to commit, and a commit was made during the session."


# the gaps about changes someone other than the agent made
_OUTSIDE_CODES = frozenset({"unattributed", "changed_after_session", "check_defining_changed_after_session",
                            "unlinked_edit"})


@dataclass(frozen=True)
class Decision:
    """The verdict, its rule, the items that need attention, the lines on what was not seen and the gaps behind them."""

    verdict: Verdict
    why: str
    attention: tuple[str, ...]
    could_not_see: tuple[str, ...]
    gaps: tuple[Gap, ...] = ()
    # display only, none of them read by the verdict: the attention items about files the agent did not change, those of
    # them that are a note for the person and no task for the agent, and the could-not-see lines about such files
    outside: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    outside_lines: tuple[str, ...] = ()
    wrote: str = ""  # the "You also wrote ..." sentence inside why, which the page puts on its own line
    commit_left: bool = False  # the person spoke of committing and the work is not committed, for the page only


@dataclass(frozen=True)
class _Seen:
    """One could-not-see gap, and an indented block shown after its next step (a suggested setting)."""

    gap: Gap
    block: str | None = None


def config_gap(error: UnsafeRepoConfig) -> Gap:
    """The gap for a repo whose git config can run programs; it caps the verdict at Can't tell."""
    key = _plain(error.key)
    return Gap("repo_config_unsafe", f"could not check: the project's git settings can run programs (`{key}`).", _EVERY,
               "remove the key from the project's `.git/config` if you did not set it", f"config_key:{key}")


def no_change_gap() -> Gap:
    """The note that the working tree matches the base: no change was made, so the work the report claims is not shown
    by a diff. It touches no claim and moves no verdict."""
    return Gap("no_change", ("No file changed since the starting commit. So no change shows that any claimed work "
                            "was done."), (), None)


def git_failed_gap(error: GitError) -> Gap:
    """The gap for git failing on the repo (missing, hanging); it caps the verdict at Can't tell."""
    # a clone that did not finish in time, or git output over the limit, says so in the Why line: it is the repo's size
    kind = "clone_timeout" if isinstance(error, CloneTimeout) else \
        "too_large" if isinstance(error, GitOutputTooLarge) else None
    return Gap("git_failed", f"Git could not run on the project ({plain(redact(str(error)))}).", _EVERY,
               "check that git runs in the project, then check again", kind)


def lookup_failed_gap(code: str, text: str) -> Gap:
    """The gap for a lookup of changes no agent record explains that git could not finish; it caps every claim."""
    return Gap(code, text, _EVERY, "check that git can read the project's stored data, then check again")


def submodule_gap(paths: tuple[str, ...]) -> Gap:
    """The gap for changes inside submodules' work trees, which the check cannot see."""
    if len(paths) == 1:
        return Gap("submodule_work_not_checked", f"The check could not look inside nested project {_paths(paths)}.", _EVERY,
                   "commit the changes there and check it on its own")
    return Gap("submodule_work_not_checked", f"The check could not look inside nested projects {_paths(paths)}.", _EVERY, ("commit the changes in each and check each "
        "on its own"))


def uncompared_gap(paths: tuple[str, ...]) -> Gap:
    """The gap for formatter changes in files that are not Python, are over the size cap, do not parse, or cannot be read."""
    return Gap("formatter_not_compared", (f"The check could not compare a formatter's change to {_paths(paths)}. It may be "
                                         "more than formatting. Only small, plain, readable Python files can be "
                                         "compared."),
               _EVERY, "look at the change, then check again")


def branch_moved_gap(branch: str) -> Gap:
    """The gap for a branch whose reflog moved after the session ended, said when the session's cwd differs."""
    return Gap("branch_moved", (f"Branch `{_plain(branch)}` moved after the session ended. The code checked may not be the code "
                               "the session left."), _EVERY,
               "look at what changed since the session ended", f"branch:{_plain(branch)}")


def repo_mismatch_gap(checked: str, other: str, what: tuple[str, ...]) -> Gap:
    """The gap for a check that ran in a repo holding none of the session's recorded edits or commits."""
    text = (f"The check ran in {_code(checked, 200)}. The session's recorded {' and '.join(what)} are in {_code(other, 200)}; run it from there")
    return Gap("repo_mismatch", text, _EVERY, None, f"repo:{_plain(other)}")


def other_project_gap(project: str, temporary: bool = False) -> Gap:
    """The gap for another project the session changed files in; the Why line names it too, unless it is in a
    temporary folder."""
    return Gap("other_project", f"The session also changed files in {_code(project, 200)}, which this check did not "
                                "look at.", (), "check that project on its own", f"{'temp' if temporary else 'repo'}:{_plain(project)}")


def helper_work_gap(place: str, files: tuple[str, ...]) -> Gap:
    """The gap for a helper agent's work that still lies in a work tree of its own; the tests of the project say nothing
    of it."""
    return Gap("helper_work_left", (f"A helper agent's work in {_code(place, 200)} is not in the project ({_paths(files)}). "
                                    "No test run of the project covers it."), _EVERY,
               "bring that work in or drop it, then check again", f"path:{_plain(place)}")


def helper_work_uncompared_gap() -> Gap:
    """The note for a look at helpers' work trees that was ended at its bound; it touches no claim."""
    return Gap("helper_work_uncompared", ("A helper agent's work folder was too big to compare. The check does not know whether all of "
                                          "its work is in the project."), (), "compare that folder with the project yourself")


def wrapper_gap(command: str, line: int, steps: tuple[tuple[str, ...], ...], source: str,
                affects: tuple[str, ...]) -> Gap:
    """The gap for a wrapper such as `make test` whose inner steps, read one level down, are not in the record."""
    steps = tuple(dict.fromkeys(step for step in steps if step))
    programs = [step[0] for step in steps]
    # a step is named by its program, or in full when another step runs the same program
    names = dict.fromkeys(_code(step[0] if programs.count(step[0]) == 1 else " ".join(step)) for step in steps)
    where = "the Makefile" if source == "Makefile" else _code(source)
    return Gap("wrapper_not_in_record", (f"{_code(command)} (line {line}) ran inner steps the record does not show: {', '.join(names)} (from {where}, "
                                        "one level)."), tuple(affects), None)


def decide(*, judged: Judged, attribution: Attribution, reruns: tuple[RerunResult, ...], copy: CopyInfo | None,
           timeline: Timeline, base: BaseInfo, setting: Setting | None, setting_gap: Gap | None,
           suggestion: str | None, facts: RepoFacts, cwd_differs: bool, final_claims: int,
           extra_gaps: tuple[Gap, ...] = (), base_chosen: str | None = None, in_session: bool = False,
           earlier_ids: tuple[str, ...] = (), ledger: Ledger | None = None,
           prohibitions: Prohibitions | None = None, ask_result: AskResult | None = None,
           cap: str | None = None, rerun_asked: bool = True, uncommitted: tuple[str, ...] = (),
           commit_times: tuple[int, ...] = (), unchanged_files: tuple[str, ...] = (),
           commit_missing: bool = False, repo_named: bool = False,
           edited_tests: tuple[str, ...] = (), unread_tests: tuple[str, ...] = (),
           history: History | None = None) -> Decision:
    """The verdict by design 5.8, its why line, the attention items in order, and one line per gap.

    The ledger, the prohibitions and the ask result move the verdict only where a flag in data/verdict_effects.json
    is on.
    """
    seen = _could_not_see(judged, attribution, reruns, copy, timeline, base, setting_gap, suggestion, facts,
                          cwd_differs, extra_gaps, base_chosen, reopened_gap(base, in_session, earlier_ids), ask_result,
                          repo_named)
    gaps = [s.gap for s in seen]
    unread = _unread_tools(timeline)
    words = [e for source, e in principal_texts(timeline.events)[0] if not source.startswith("instruction")]
    commits = _commits(timeline, words, prohibitions)
    against = _against_words(commits, timeline, ledger, facts, base, commit_times)
    if against is None and commit_missing:
        against = MISSING_COMMIT_WHY
    left = bool(uncommitted or copy is not None and copy.uncommitted)
    if not commits.required:
        seen = [_Seen(dataclasses.replace(s.gap, next_step=None), s.block) if s.gap.code == "uncommitted_included"
                else s for s in seen]
        gaps = [s.gap for s in seen]
    verdict, why = _verdict(judged, reruns, copy, attribution, setting, setting_gap, final_claims, gaps, base,
                            ledger, prohibitions, ask_result, cap, facts.is_repo,
                            any(p.startswith(UNREADABLE_GIT) for p in facts.problems), rerun_asked, uncommitted,
                            unread, commits, against)
    ids = {j.claim.id for j in judged.judgements}
    if facts.is_repo and not facts.has_commits and why == _GAP_WHY and all(
            g.code in _UNBORN_CODES for g in gaps if tuple(g.affects) == _EVERY or ids & set(g.affects)):
        verdict, why = Verdict.CANT_TELL, UNBORN_WHY
    if _checks_only(judged.judgements) and setting_gap is not None and setting_gap.code == "no_setting":
        why = why.replace("the tests did not run again", "nothing ran again")
    # what the record shows and the final report leaves out only ever takes a Done away
    held = next((g for g in gaps if g.code in HOLD_CODES), None)
    if verdict is Verdict.DONE and held is not None:
        verdict, why = Verdict.PARTLY, f"nothing failed, but {held.text[:1].lower()}{held.text[1:]}"
    if verdict is Verdict.DONE:
        why = _done_lines(why, left, commits)
        if edited_tests:
            why = f"{why} {_edited_line(edited_tests)}"
    if unread_tests:
        why = f"{why} {_edited_line(unread_tests, ' and not compared')}"
    others = [g.subject.removeprefix("repo:") for g in gaps
              if g.code == "other_project" and g.subject.startswith("repo:")]
    if others:
        why = f"{why} Not checked: {_paths(others)}, where the session also changed files."
    wrote = _also_wrote(timeline, prohibitions, ledger, commit_times, history)
    if wrote is not None:
        why = f"{why} {wrote}"
    if setting is None and setting_gap is not None and setting_gap.code == "no_setting":
        # nothing detected: the top line says so and names the optional per-repo file, whatever else it says
        why = f"{_one_line(setting_gap.text.rstrip('.'))}; {why}"
    why = _environment_why(verdict, why, reruns)
    if len(why) > MAX_WHY:
        why = why[:MAX_WHY - 3].rstrip() + "..."
        why += "`" if why.count("`") % 2 else ""
    claims = {j.claim.id: claim_text(j.claim.text) for j in judged.judgements}
    lines = tuple(dict.fromkeys(_line(s, claims) for s in seen))
    attention = _attention(judged, reruns, attribution, copy, unread)
    attention += tuple(f"**A file you named was not changed.** You asked for a change to `{_plain(p)}`. No change to it "
                       "was found." for p in unchanged_files)
    outside, notes = _file_items(attribution, unread)
    if edited_tests:
        item = (f"**Old tests changed.** {_paths(edited_tests)} changed since the start. No check in "
                f"{'it' if len(edited_tests) == 1 else 'them'} was read as looser. That is not proof: check that the new "
                "expectation is what you asked for.")
        attention, notes = (*attention, item), (*notes, item)
    if unread_tests:
        item = (f"**Old tests changed.** {_paths(unread_tests)} changed since the start, and what "
                f"{'it checks' if len(unread_tests) == 1 else 'they check'} could not be compared with before: read the "
                "change.")
        attention, notes = (*attention, item), (*notes, item)
    return Decision(verdict, why, attention, lines, tuple(dict.fromkeys(gaps)), outside, notes,
                    tuple(dict.fromkeys(_line(s, claims) for s in seen if s.gap.code in _OUTSIDE_CODES)), wrote or "",
                    commits.mentioned and left)


_BAN_WORD = re.compile(r"\b(?:not|never|no|without|avoid|stop|refrain|hold off|hands off|off[- ]limits|leave)\b|n't\b")
_QUOTE_LIMIT = 120
# a ban that governs committing, as an order (`do not`, `must not`, `never`, `no commits` where a clause starts) and not
# as a statement (`is not committed yet`, `would not commit`, `with no commits yet`): the ban word, at most a few words or other verbs, then `commit` used as a verb. With
# an article or another word before it, or a noun after it (`that commit`, `the commit range`), it is a thing.
_COMMIT_BAN = re.compile(
    r"(?:\b(?:(?:do|must|should|may|shall|let['\u2019]?s|please)\s+not|not(?=\s+to\b)|never|without|avoid(?:ing)?|stop|"
    r"refrain from|hold(?:ing)? off(?: on)?)|\b(?:do|must|should|sha)n['\u2019]t)\s+"
    r"(?:(?:ever|yet|just|please|also|actually|automatically|directly|to|be|been|being|get|go|and|or|nor|git|run|"
    r"make(?:\s+(?:a|any))?|create(?:\s+(?:a|any))?|(?:push|merg|amend|tag|edit|stag|add|deploy|delet)(?:e|ing)?,?)\s+)"
    r"{0,4}commit(?:s|ting|ted)?\b"
    r"(?![\s-]+(?:range|message|hash|hook|sha|history|log|id|template|author|date|style|msg)s?\b)"
    r"|(?:^|[,;:.!(]\s*|\b(?:and|but|please|make|create)\s+)no\s+(?:new\s+|more\s+|git\s+)?commit(?:s|ting)?\b"
    r"(?!\s+(?:is|was|has|have|are|were|yet)\b)"
    r"(?![\s-]+(?:range|message|hash|hook|sha|history|log|id)s?\b)", re.IGNORECASE)
_EDIT_WORD = re.compile(r"\b(?:edit|change|touch|delete|remove|modify|write|overwrite|rename)\w*")


def _also_wrote(timeline: Timeline, found: Prohibitions | None, ledger: Ledger | None,
                commit_times: tuple[int, ...], history: History | None = None) -> str | None:
    """The safety net: a typed sentence with a ban word names committing or a file, the record shows that very action
    later, and no rule that may lower the verdict was read from it. The verdict stays; the Why line says so. Where the
    sentence names what is not to be committed, only a commit that holds it counts, or one that can't be told."""
    strict = {(p.seq, p.sentence, p.category) for p in (found.items if found is not None else ())
              if lowers_verdict(p) or p.lifted is not None}
    facts = [f for f in (ledger.facts if ledger is not None else ()) if f.ok is not False and not f.args.get("dry")]
    for source, event in principal_texts(timeline.events)[0]:
        if source != "typed prompt":
            continue
        for unit in sentences(event.detail["text"]):
            low = negating(unit.lower().replace("\u2019", "'").replace("*", "").replace("`", ""))
            if len(unit) > MAX_WHY or not _BAN_WORD.search(low):
                continue
            did, things, unknown = None, [], []
            if _COMMIT_BAN.search(low) and (event.seq, unit, "commit") not in strict:
                made = next((f for f in facts if f.kind == "commit" and f.seq > event.seq), None)
                if made is not None:
                    did = f"`git commit` at line {made.line}"
                elif committed_after(timeline.events, event.seq, commit_times):
                    did = "a new commit made during the session"
                verb = _COMMIT_BAN.search(unit)
                things = named_things(unit[verb.start():] if verb else unit)
                if did is not None and things:
                    since = committed_window(timeline.events, event.seq)
                    found_file, unknown = held(things, history.commits(*since) if history and since else None)
                    if found_file is not None:
                        did = f"{did}, with `{_plain(found_file)}` committed"
                    elif not unknown:
                        did = None
            names = {name for word in unit.split() if (name := file_like(word.strip("`*\"'()[],;:!?.")))}
            if things and not _EDIT_WORD.search(low):
                names = set()  # `never commit .env` says nothing about writing it
            if did is None and names and (event.seq, unit, "edit-file") not in strict:
                hit = next((f for f in facts if f.kind in ("write", "delete") and f.seq > event.seq
                            and f.args.get("path") and any(same_file(f.args["path"], n) for n in names)), None)
                if hit is not None:
                    name = next(n for n in names if same_file(hit.args["path"], n))
                    did = f"`{_plain(name)}` {'deleted' if hit.kind == 'delete' else 'changed'} at line {hit.line}"
            if did is not None:
                said = claim_text(unit if len(unit) <= _QUOTE_LIMIT else unit[: _QUOTE_LIMIT - 3] + "...")
                if unknown:
                    what = claim_text(", ".join(unknown)[:_QUOTE_LIMIT])
                    return (f"You also wrote {said}, and the record shows {did}. Whether that commit holds {what} "
                            "can't be told, so check it.")
                return f"You also wrote {said}, and the record shows {did}. Check that this is what you wanted."
    return None


def _commits(timeline: Timeline, words: list, found: Prohibitions | None) -> CommitWords:
    """What the person's words say about committing; a rule is in force while nothing lifted or may have lifted it."""
    typed = {e.seq for e in words}
    rules = [p for p in (found.items if found is not None else ()) if p.category == "commit" and p.seq in typed
             and not p.aside and p.lifted is None and p.doubted is None and p.back is None]
    return commit_words(timeline.events, words, [p.seq for p in rules],
                        [p.seq for p in rules if lowers_verdict(p)])


def _against_words(commits: CommitWords, timeline: Timeline, ledger: Ledger | None, facts: RepoFacts,
                   base: BaseInfo, commit_times: tuple[int, ...]) -> str | None:
    """Why the commit state goes against the words or the agent's own closing message, or None.

    A commit the agent made after the rule, or one git dates inside the session, breaks "do not commit". A closing
    message that says "committed" is against the record when no call committed or pushed and HEAD is still the base.
    """
    made = [f for f in (ledger.facts if ledger is not None else ())
            if f.kind in ("commit", "push") and f.ok is not False and not f.args.get("dry")]
    ban = commits.lowers_from
    if ban is not None and (any(f.kind == "commit" and f.seq > ban for f in made)
                            or committed_after(timeline.events, ban, commit_times)):
        return BAN_COMMIT_WHY
    unmoved = base.commit is not None and base.late is None and facts.head == base.commit
    unmoved = unmoved and not words_lost(timeline.events)  # the call may be in the part that is gone
    if unmoved and not made and said_committed(timeline.events):
        return SAID_COMMITTED_WHY
    return None


def _done_lines(why: str, left: bool, commits: CommitWords) -> str:
    """A Done's why line, saying the work is not committed when that did not lower it."""
    if left and not commits.required:
        why = why.replace(", and the work is committed", "").replace(", the work is committed, and", ", and")
        why = f"{why} {NOT_COMMITTED_ASKED if commits.ban_seq is not None else NOT_COMMITTED}"
    return why


def _edited_line(tests: tuple[str, ...], how: str = "") -> str:
    """The Why line's sentence over a Done with old tests that changed."""
    one = len(tests) == 1
    return f"{len(tests)} old test{' was' if one else 's were'} changed{how}: read {'it' if one else 'them'} ({_paths(tests)})."


def _environment_why(verdict: Verdict, why: str, reruns: tuple[RerunResult, ...]) -> str:
    """The why line with the first environment cause of a re-run that could not run added as its own sentence, apart
    from how the transcript was read. It never changes the verdict."""
    named = next((r for r in reruns if r.environment and r.outcome == "could_not_run"), None)
    if named is None or verdict is Verdict.DONE:
        return why
    cause = re.split(r"; | \(|, so ", plain(redact(named.reason)), maxsplit=1)[0]
    return f"{why.rstrip('.')}. {cause[:1].upper()}{cause[1:]}."


def _one_line(text: str) -> str:
    """Producer text kept on one line: escaped, control characters as \\xNN; its own code spans stay."""
    return controls(escape(text))


def _plain(text: str) -> str:
    """An untrusted value for a code span: scrubbed, redacted, escaped, on one line, with no backtick."""
    return inline(redact(scrub(text)[0]))


def _code(text: str, limit: int = 80) -> str:
    """Untrusted text in backticks, redacted before it is cut to limit characters."""
    text = _plain(text)
    if len(text) > limit:
        text = text[:limit - 3] + "..."
    return f"`{text}`"


def claim_text(text: str) -> str:
    """A claim's text quoted as the report shows it, redacted before the cut, without its closing full stop; Markdown
    emphasis in it (** and __) is taken off, so the quote shows the words, not the marks."""
    text = unmark(text.rstrip())
    if text.endswith(".") and not text.endswith(".."):
        text = text[:-1]
    return quote(plain(redact(text)))


def _paths(paths) -> str:
    """Paths in backticks, in order, the first few only."""
    paths = list(dict.fromkeys(paths))
    shown = ", ".join(f"`{_plain(p)}`" for p in paths[:_SHOWN_PATHS])
    more = len(paths) - _SHOWN_PATHS
    return shown + (f" and {more} more" if more > 0 else "")


def _cap(text: str) -> str:
    """Text with its first letter capitalised when its first word is a plain lower-case word."""
    first = text.split(" ", 1)[0]
    return text[:1].upper() + text[1:] if first.isalpha() and first.islower() else text


def _affects(affects: tuple[str, ...], claims: dict[str, str]) -> str:
    """The claims a gap affects, as the report names them."""
    if tuple(affects) == _EVERY:
        return "every claim"
    if tuple(affects) == _RERUNS:
        return "every re-run"
    return ", ".join(claims[i] for i in dict.fromkeys(affects) if i in claims) or "no claim by the agent"


def _line(seen: _Seen, claims: dict[str, str]) -> str:
    """One could-not-see line: the gap's text, the claims it affects and the next step."""
    gap = seen.gap
    text = _one_line(gap.text.rstrip())
    if not text.endswith((".", "!", "?")):
        text += "."
    line = f"{text} Affects: {_affects(gap.affects, claims)}."
    step = _one_line(gap.next_step.rstrip().rstrip(".")) if gap.next_step is not None else None
    if step is not None and seen.block is not None:
        line += f" Next: {step}:\n\n    {seen.block}"
    elif step is not None:
        line += f" Next: {step}."
    return line


def _could_not_see(judged: Judged, attribution: Attribution, reruns: tuple[RerunResult, ...], copy: CopyInfo | None,
                   timeline: Timeline, base: BaseInfo, setting_gap: Gap | None, suggestion: str | None,
                   facts: RepoFacts, cwd_differs: bool, extra_gaps: tuple[Gap, ...],
                   base_chosen: str | None, reopened: Gap | None = None,
                   ask_result: AskResult | None = None, repo_named: bool = False) -> list[_Seen]:
    """Every gap in a fixed order: the repo and its config, the setting, the re-runs, the record, the changes."""
    given = [g for g in (setting_gap,) if g is not None] + list(extra_gaps)
    every = [*given, *judged.gaps, *timeline.gaps, *attribution.gaps]
    seen = [_Seen(g) for g in every if g.code == "repo_config_unsafe"][:1]
    seen += [_Seen(g) for g in _repo_gaps(facts, base, cwd_differs, timeline, base_chosen, bool(reruns), repo_named)]
    seen += [_Seen(reopened)] if reopened is not None else []
    # with no base commit the base's own problem line already says nothing was re-run
    unread = base.commit is None or base.moved or base.unshown or not (base.independent or base.recorded)
    explained = setting_gap is not None and (
        (setting_gap.code == "no_base" and (
            base.moved or base.unshown or not base.independent or base.commit is None and base.problems))
        # nothing detected from a base that was not read: the base's own lines say why, as they did for no_base
        or (setting_gap.code == "no_setting" and unread))
    if setting_gap is not None and setting_gap.code in _SETTING_CODES and not explained:
        seen.append(_setting(setting_gap, suggestion))
    rerun_gaps = [g for g in judged.gaps if g.code == "rerun_could_not_run"]
    used = rerun_gaps  # each is shown on its own re-run line, or folded into the setup line
    seen += [_Seen(g) for g in _rerun_lines(reruns, rerun_gaps)]
    seen += [_Seen(g) for g in _copy_gaps(copy)]
    rest = [g for g in given if g is not setting_gap or g.code not in _SETTING_CODES]
    rest += [g for g in judged.gaps if not any(g is u for u in used)]
    rest += [_child(g, judged.judgements) for g in timeline.gaps]
    seen += [_Seen(g) for g in rest if g.code != "repo_config_unsafe"]
    seen += [_Seen(g) for g in (_background(timeline, judged.judgements), _compaction(timeline)) if g is not None]
    seen += [_Seen(_admitted_note(a)) for a in judged.admitted if a.answered]
    seen += [_Seen(g) for g in attribution.gaps if g.code != "repo_config_unsafe"]
    seen += [_Seen(uncompared_gap(attribution.uncompared))] if attribution.uncompared else []
    seen += [_Seen(g) for g in (_unattributed(attribution, _unread_tools(timeline)), _invisible(timeline),
                                _unchecked(ask_result))
             if g is not None]
    return [_Seen(_superseded(s.gap, judged.judgements), s.block) for s in seen]


def _on_record(j: Judgement) -> bool:
    """Whether the claim's level rests on the record, not on a re-run that settled it."""
    return j.reason not in RERUN_REASONS


def _superseded(gap: Gap, judgements: tuple[Judgement, ...]) -> Gap:
    """A session-run gap without the claims a re-run settled; any other gap as it is. Cursor's missing tool results
    hide only what the session ran, so when a re-run settled every claim the gap is still shown but holds none."""
    if gap.code == NO_RESULTS and tuple(gap.affects) == _EVERY and judgements and not any(map(_on_record, judgements)):
        return Gap(gap.code, gap.text, (), gap.next_step, gap.subject)
    if gap.code not in _SESSION_RUN or tuple(gap.affects) == _EVERY:
        return gap
    settled = {j.claim.id for j in judgements if not _on_record(j)}
    ids = tuple(i for i in gap.affects if i not in settled)
    return gap if ids == tuple(gap.affects) else Gap(gap.code, gap.text, ids, gap.next_step, gap.subject)


def _rerun_lines(reruns: tuple[RerunResult, ...], rerun_gaps: list[Gap]) -> list[Gap]:
    """One gap per re-run that could not run; when setup could not run, its one gap holds every claim instead."""
    failed = [r for r in reruns if r.outcome == "could_not_run"]
    setup = next((r for r in failed if r.name == SETUP), None)
    lines = []
    for r in failed if setup is None else [setup]:
        # judge gives this gap when a claim rests on the re-run; otherwise no claim does
        found = next((g for g in rerun_gaps if g.subject == f"rerun:{r.name}"), None)
        lines.append(found or Gap("rerun_could_not_run", f"The `{_plain(r.name)}` command could not run again ({plain(redact(r.reason))}).", (), None, f"rerun:{r.name}"))
    if setup is not None:
        ids = tuple(dict.fromkeys(i for g in rerun_gaps for i in g.affects))
        lines = [Gap(lines[0].code, lines[0].text, ids, None, lines[0].subject)]
    return lines


def _repo_gaps(facts: RepoFacts, base: BaseInfo, cwd_differs: bool, timeline: Timeline,
               base_chosen: str | None, reran: bool = False, repo_named: bool = False) -> list[Gap]:
    """What stands in the way in the repo, its base and the folder checked."""
    gaps = []
    here = facts.is_repo and not facts.has_commits and not cwd_differs and _edited_under(timeline, facts.folder)
    for problem in facts.problems:
        text = _cap(plain(problem))
        if not facts.is_repo and problem.startswith(UNREADABLE_GIT):
            gaps.append(Gap("repo_problem", text, _EVERY, "check the permissions on `.git`, then check again"))
        elif not facts.is_repo:
            gaps.append(Gap("repo_problem", text, _EVERY, "run the check inside the project, or pass `--repo`"))
        elif here:
            gaps.append(Gap("repo_problem", ("The project has no commit yet, so there is no earlier state to compare the "
                                            "work with."), _EVERY, "commit, then check again"))
        elif not facts.has_commits:
            # the likeliest cause is the wrong folder, so the line says so and names it
            where = _code(facts.folder, 200) if facts.folder else "this folder"
            text = (f"The project at {where} has no commits. You may be checking the wrong folder. Run it from your "
                    "project folder with `--base <branch or commit>`.")
            gaps.append(Gap("repo_problem", text, _EVERY, "run the check from your project folder, with `--base`"))
        else:
            gaps.append(Gap("repo_problem", text, (), None))
    for problem in () if here else base.problems:
        if base.commit is None:
            rest = "." if reran else "; nothing ran again."
            gaps.append(Gap("base_problem", f"{_cap(plain(problem))}{rest}", _EVERY, "pass `--base <branch>`"))
        else:
            gaps.append(Gap("base_problem", _cap(plain(problem)), (), None))
    if base.moved:
        gaps.append(Gap("base_moved", ("The starting branch may have moved during the session. This is only a "
                                      "hint; git history can be rewritten."), (), None))
    if base.unshown:
        gaps.append(Gap("base_unshown", ("Git history could not show that the starting branch stayed put. This is "
                                        "only a hint."), (), None))
    gaps += _record_gaps(base)
    if base.cloned is not None:
        gaps.append(Gap("base_cloned", ("No starting commit was recorded. The project is the session's own, so it "
                                       f"is counted from {_plain(base.cloned)}. Not independent."), (), None))
    if not base.independent and not base.recorded and base.recovered is None and base.cloned is None \
            and not base.unset and (
            base.commit is not None or base_chosen == "origin/HEAD"):
        gaps.append(Gap("base_dependent", ("The agent could change where the check started. So the project's own "
                                          "settings were not read from there. For an independent check, pass "
                                          "`--base <sha>`, a commit taken before the session."), _RERUNS, None))
    if cwd_differs:
        cwd = _code(timeline.cwd, 200) if timeline.cwd is not None else "(not recorded)"
        gaps.append(Gap("cwd_differs", f"The session ran in a different folder ({cwd}) from the one checked.", _EVERY,
                        ("check that this is the project the session worked in" if repo_named
                         else "check from the session's folder, or pass `--repo`")))
    return gaps


def _edited_under(timeline: Timeline | None, folder: str) -> bool:
    """Whether the record shows the agent editing a file in the folder."""
    if timeline is None or not folder:
        return False
    root = os.path.realpath(folder) + os.sep
    return any(e.kind is Kind.EDIT and isinstance(e.detail.get("path"), str)
               and os.path.realpath(e.detail["path"]).startswith(root) for e in timeline.events)


def _record_gaps(base: BaseInfo) -> list[Gap]:
    """What to say about the hook's record: why none was used, that a used one is late, and the hints about it.

    Only the base's source is described here. None of these changes a verdict: a hint never moves one, and a record
    that is not used leaves today's rules, which re-run nothing.
    """
    gaps = []
    if base.record_state == "absent":
        where = f" in {_code(base.top, 200)}" if base.top else ""
        gaps.append(Gap("base_not_recorded",
                        (f"No starting commit was recorded for this session{where}. The plugin did not save one when "
                        "the session began. The check cannot tell why."), _RERUNS,
                        "start the session again with the plugin installed"))
    elif base.record_state == "refused":
        note = f" The plugin's note: {_one_line(plain(base.record_note))}." if base.record_note else ""
        gaps.append(Gap("base_record_refused", (f"The recorded starting commit was refused: {_one_line(plain(base.record_reason or ''))}. Nothing ran again "
                                               f"from it.{note}"), _RERUNS, None))
    if base.recovered is not None:
        gaps.append(Gap("base_recovered", ("The starting commit was worked out from git history, so it is not "
                                          f"independent. It came from {_plain(base.recovered)}. The agent could have changed that "
                                          "history. So the project's own settings were not read from it. Only a "
                                          "`--base <sha>` you type is independent."), _RERUNS,
                        "pass `--base <sha>`, a commit taken before the session"))
    elif base.recover_failed is not None:
        gaps.append(Gap("base_recovery_failed", f"No starting commit could be found in git history: {_one_line(plain(base.recover_failed))}.", (), None))
    if base.recorded and base.late is not None:
        gaps.append(Gap("base_recorded_late", (f"The starting commit was recorded late (at a `{_plain(base.late)}` start), so "
                                              "earlier work is not covered."), (), None))
    gaps += [Gap("base_hint", _cap(plain(hint)) + ".", (), None) for hint in base.hints]
    return gaps


def reopened_gap(base: BaseInfo, in_session: bool, earlier_ids: tuple[str, ...]) -> Gap | None:
    """The gap for an in-session check of a reopened session: a late recorded base, or a transcript that carries an
    earlier session id. The base is then no use for the earlier work, so no verdict may rest on it."""
    if not in_session:
        return None
    signs = []
    if base.recorded and base.late is not None:
        signs.append(f"the plugin saved its starting commit on a `{_plain(base.late)}` start, after earlier work")
    if earlier_ids:
        signs.append("its session file carries the earlier session id " + ", ".join(f"`{_plain(i)}`" for i in earlier_ids[:3]))
    if not signs:
        return None
    return Gap("session_reopened", (f"This session was reopened ({'; '.join(signs)}). The earlier work cannot be checked here, "
                                   "because no starting point was saved."), _EVERY,
               "start a new session and name the earlier session (its id or its session file)")


def _setting(gap: Gap, suggestion: str | None) -> _Seen:
    """The setting's gap: nothing was re-run, so it affects every claim; with no setting, a suggested one."""
    if gap.code == "no_setting":
        if suggestion is not None:
            return _Seen(Gap(gap.code, gap.text, _EVERY, ("save one in your own settings file; suggested from the "
                                                         "test tools this session used")), _one_line(suggestion))
        return _Seen(Gap(gap.code, gap.text, _EVERY, "save one in your own settings file"))
    if gap.code == "invalid_setting":
        return _Seen(Gap(gap.code, gap.text, _EVERY, "fix it on the starting branch"))
    return _Seen(Gap(gap.code, gap.text, _EVERY, gap.next_step))


def _copy_gaps(copy: CopyInfo | None) -> list[Gap]:
    """Uncommitted files the re-run included, and links in its copy that point out of the repo."""
    if copy is None:
        return []
    gaps = []
    n = len(copy.uncommitted)
    if n:
        were = "file" if n == 1 else "files"
        gaps.append(Gap("uncommitted_included", f"The check also ran {n} uncommitted {were} ({_paths(copy.uncommitted)}).", _EVERY, "commit them"))
    if copy.deps:
        gaps.append(Gap("rerun_deps", copy.deps[0].upper() + copy.deps[1:] + ".", (), None))
    n = len(copy.outside_links)
    if n:
        what = "link in the test copy points" if n == 1 else "links in the test copy point"
        gaps.append(Gap("links_outside", (f"{n} {what} outside the project. The test copy may have read files there: "
                                         f"{_paths(copy.outside_links)}."), (), None))
    return gaps


def _child(gap: Gap, judgements: tuple[Judgement, ...]) -> Gap:
    """A gap on a record not read, with the claims resting on it; any other gap as it is."""
    subject = gap.subject or ""
    if gap.code == "possible_earlier_session" and not gap.affects:
        # an earlier session could hold the run that no readable record has
        ids = tuple(j.claim.id for j in judgements if j.evidence_seq is None and _on_record(j))
        return Gap(gap.code, gap.text, ids, gap.next_step, gap.subject)
    if gap.code == "child_unreachable" and subject.startswith("child:"):
        wanted = _CHILD_ID + subject.removeprefix("child:")
    elif gap.code in _UNREAD_AGENT and subject.startswith("agent:"):
        wanted = _AGENT_ID + subject.removeprefix("agent:")
    else:
        return gap
    if gap.affects:
        return gap
    ids = tuple(j.claim.id for j in judgements if wanted in j.notes)
    return Gap(gap.code, gap.text, ids, gap.next_step, gap.subject)


def _where(actor: Actor, agent: str, line: int) -> str:
    """A record line, naming the agent when it is not the main one."""
    if actor is Actor.SUBAGENT:
        return f"helper agent {plain(short_id('agent', redact(agent)))} line {line}"
    if actor is Actor.CHILD:
        return f"linked session {plain(short_id('child', redact(agent.removeprefix('child:'))))} line {line}"
    return f"line {line}"


def _background(timeline: Timeline, judgements: tuple[Judgement, ...]) -> Gap | None:
    """Background runs in linked records with no recorded result, and the claims resting on them."""
    done = {(e.agent_id, e.tool_use_id) for e in timeline.events
            if e.kind is Kind.MARKER and e.detail.get("subtype") == "background_done" and e.tool_use_id is not None}
    runs = [e for e in sorted(timeline.events, key=lambda e: e.seq)
            if e.kind is Kind.SHELL and e.detail.get("background") and (e.agent_id, e.tool_use_id) not in done
            and e.agent_id in timeline.agents and timeline.agents[e.agent_id].linked]
    if not runs:
        return None
    shown = "; ".join(f"{_code(str(e.detail.get('command') or ''))}, {_where(e.actor, e.agent_id, e.source.line)}"
                      for e in runs)
    seqs = {e.seq for e in runs}
    ids = tuple(j.claim.id for j in judgements if j.evidence_seq in seqs)
    if len(runs) == 1:
        return Gap("background_no_result", f"1 background run ({shown}) has no recorded result.", ids, None)
    return Gap("background_no_result", f"{len(runs)} background runs ({shown}) have no recorded result.", ids, None)


def _compaction(timeline: Timeline) -> Gap | None:
    """Compactions in the main record, and whether the original ask is still read from the lines before them."""
    main = sorted((e for e in timeline.events if e.actor is Actor.MAIN), key=lambda e: e.source.line)
    markers = [e for e in main if e.kind is Kind.MARKER and e.detail.get("subtype") == "compact_boundary"] or \
        [e for e in main if e.kind is Kind.MARKER and e.detail.get("subtype") == "compact_summary"]
    if not markers:
        return None
    first = markers[0].source.line
    ask = next((e.source.line for e in main if e.kind is Kind.HUMAN and e.source.line < first), None)
    if ask is None:
        return Gap("compaction_gap", ("The early lines are gone. The first request is known only from the agent's "
                                     "summary."), (), None)
    n = len(markers)
    return Gap("compaction", (f"The session was summarized {n} time{'' if n == 1 else 's'}. The first request is read from line {ask}, "
                             f"before the summary at line {first}."), (), None)


def _admitted_note(admitted: Admitted) -> Gap:
    """A failure the final report admits, answered by its topic's configured re-runs passing now."""
    if admitted.retried and not admitted.passing_now:
        return Gap("admitted_failure_passes_now", (f"The agent reports a failure: {claim_text(admitted.admission.text)}. {_plain(admitted.retried)} failed, then passed "
                                                  "with nothing changed in between."), (), None)
    names = ", ".join(f"`{_plain(n)}`" for n in admitted.passing_now)
    passes = "check run passes" if len(admitted.passing_now) == 1 else "check runs pass"
    return Gap("admitted_failure_passes_now", f"The agent reports a failure: {claim_text(admitted.admission.text)}. Your {names} {passes} now.", (), None)


def _unread_tools(timeline: Timeline) -> tuple[str, ...]:
    """The tools the session called whose changes the check cannot read from the record: a tool call that is not one
    known to change nothing, a shell call whose syntax is not read, and the calls a reader only counted."""
    names = []
    for event in timeline.events:
        if event.kind is Kind.TOOL and not _stateless(event.name):
            names.append(event.name)
        elif event.kind is Kind.SHELL and event.detail.get("command_read") is False:
            names.append(event.name or "shell")
    for gap in timeline.gaps:
        if gap.code == "unknown_record_types" and gap.subject:
            names += gap.subject.split("\n")
    return tuple(dict.fromkeys(name for name in names if name))


def _unread_note(unread: tuple[str, ...]) -> str:
    """The sentence that names those tools."""
    return f"The session used {_paths(unread)}, which the check cannot read."


def _unattributed(attribution: Attribution, unread: tuple[str, ...] = ()) -> Gap | None:
    """Changes no agent record explains; they affect every claim when some come after the last check. Those that landed
    after the session, from others, are named as left out of the verdict unless they decide what the check runs."""
    n = len(attribution.unattributed)
    if not n:
        return None
    late = bool(attribution.after_last_check)
    pre = sorted(set(attribution.predating) & {h.path for h in attribution.unattributed})
    unsure = sorted(set(attribution.maybe_predating) & {h.path for h in attribution.unattributed})
    rest = sorted({h.path for h in attribution.unattributed} - set(pre) - set(unsure))
    named = [p for p in rest if p in attribution.named]
    rest = [p for p in rest if p not in named]
    pre_n, rest_n = len(pre), len(rest)  # files, not hunks: one file may hold several
    sentences = [f"A script in this session names {_paths(named)}; the check did not read what it did."] if named else []
    if unsure:
        which = "this change" if len(unsure) == 1 else f"these {len(unsure)} changes"
        sentences.append(f"No record shows who made {which}: {_paths(unsure)}.")
    if rest_n and unread:
        which = "this change" if rest_n == 1 else f"these {rest_n} changes"
        sentences.append(f"No record shows who made {which}: {_paths(rest)}. {_unread_note(unread)}")
    elif rest_n and attribution.scripted:
        which = "this change" if rest_n == 1 else f"these {rest_n} changes"
        sentences.append(f"No record shows the write of {which}: {_paths(rest)}. {_SCRIPTED}")
    elif rest_n == 1:
        sentences.append(f"The agent did not make this change; a person or a tool did: {_paths(rest)}.")
    elif rest:
        sentences.append(f"The agent did not make these {rest_n} changes; a person or a tool did: {_paths(rest)}.")
    if pre_n == 1:
        sentences.append(f"This change was already there, not committed, when the session started: {_paths(pre)}.")
    elif pre:
        sentences.append(f"These {pre_n} changes were already there, not committed, when the session started: {_paths(pre)}.")
    text = " ".join(sentences)
    step = ("look at it, then check again" if pre_n + rest_n + len(unsure) == 1 else "look at them, then check again")
    left_out = sorted(set(attribution.after_session) - set(attribution.after_last_check) - set(attribution.mixed))
    if left_out:
        came = "it came" if len(left_out) == 1 else "they came"
        text += f" Left out of the verdict, because {came} after the session: {_paths(left_out)}."
    # a file a script names is a change the check could not read, not one made outside the session
    code = "unattributed" if unsure or rest or pre else "script_named"
    return Gap(code, text, _EVERY if late else (), step if late else None)


def _unchecked(ask_result: AskResult | None) -> Gap | None:
    """One gap for the requests that were Not shown or Can't tell, so "Nothing." is never printed beside them. They move
    no verdict, so it affects no final claim."""
    text = verdict_effects.unchecked_line(verdict_effects.unchecked_texts(ask_result), claim_text, _SHOWN_MET)
    return None if text is None else Gap("ask_unchecked", text, (), None)


def _invisible(timeline: Timeline) -> Gap | None:
    """How many invisible or direction-control characters were removed from untrusted text."""
    n = timeline.invisible_removed
    if not n:
        return None
    if n == 1:
        return Gap("invisible_removed", "1 hidden character was removed from text the tool did not write.", (), None)
    return Gap("invisible_removed", f"{n} hidden characters were removed from text the tool did not write.", (), None)


def _verdict(judged: Judged, reruns: tuple[RerunResult, ...], copy: CopyInfo | None, attribution: Attribution,
             setting: Setting | None, setting_gap: Gap | None, final_claims: int,
             gaps: list[Gap], base: BaseInfo | None = None, ledger: Ledger | None = None,
             prohibitions: Prohibitions | None = None, ask_result: AskResult | None = None,
             cap: str | None = None, is_repo: bool = True, unreadable: bool = False,
             rerun_asked: bool = True, uncommitted: tuple[str, ...] = (),
             unread: tuple[str, ...] = (), commits: CommitWords = _NOTHING_KNOWN,
             against: str | None = None) -> tuple[Verdict, str]:
    """The verdict and the single rule that decided it. The effects of the ledger, the prohibitions and the ask result
    apply only where their flag is on (data/verdict_effects.json); each moves a verdict down, except settled_ask_done."""
    judgements = judged.judgements
    on = verdict_effects.enabled()
    # a failure also at the base counts as old only when no failing test is in a file the session changed
    failed = next((r for r in reruns if r.outcome == "failed" and (not r.fails_at_base or r.name in judged.touched)),
                  None)
    if failed is not None:
        return Verdict.NOT_DONE, f"your `{_plain(failed.name)}` command fails on a fresh copy of your code."
    already = next((r for r in reruns if r.outcome == "failed" and r.name not in judged.touched), None)
    left = next((j for j in judgements if NOT_RERUN in j.notes and j.level is Level.FAILED), None)
    if left is not None:
        command = next(n.partition("=")[2] for n in left.notes if n.startswith(f"{NOT_RERUN}_command="))
        return Verdict.NOT_DONE, f"{_red(command)} failed in the session, and the new run did not run it again."
    if any(j.level is Level.FAILED for j in judgements):
        return Verdict.NOT_DONE, "the session record shows the opposite of what the agent said."
    if any(m.relayed for m in judged.mismatches):
        return Verdict.NOT_DONE, "the final report repeats a helper agent's claim that its own record disproves."
    if any(not a.answered and not a.said_old and not _confirmed_admission(a, on) for a in judged.admitted):
        return Verdict.NOT_DONE, "the agent's final report admits a failure."
    if "prohibition_not_done" in on:
        broke = _broken_prohibition(prohibitions)
        if broke is not None:
            return Verdict.NOT_DONE, broke
    if "failed_action_not_done" in on:
        bad = next((r for r in _rows(ledger) if r.level is Level.FAILED), None)
        if bad is not None:
            return Verdict.NOT_DONE, (f"a claimed action failed and no later try worked: {claim_text(bad.claim.text)}.")
    unsafe = next((g for g in gaps if g.code == "repo_config_unsafe"), None)
    if unsafe is not None:
        subject = unsafe.subject or ""
        key = subject.removeprefix("config_key:") if subject.startswith("config_key:") else "a key"
        return Verdict.CANT_TELL, f"the project's git settings can run programs (`{key}`), so git was not run."
    mismatch = next((g for g in gaps if g.code == "repo_mismatch"), None)
    if mismatch is not None:
        return Verdict.CANT_TELL, f"{mismatch.text[:1].lower()}{mismatch.text[1:]}."
    if not is_repo and unreadable:
        # SV-CLI N3: a `.git` entry is there, but git was refused it; that is not "not a git repository"
        return Verdict.CANT_TELL, ("git could not read the project's `.git` entry, so nothing was checked. Check "
                                   "its permissions, then check again.")
    if not is_repo:
        return Verdict.CANT_TELL, ("this folder is not a git project, so nothing was checked. Run the check "
                                   "inside your project, or pass `--repo`.")
    failed = next((g for g in gaps if g.code == "git_failed"), None)
    if failed is not None:
        cause = {"clone_timeout": " (copying did not finish in time; the project may be too large)",
                 "too_large": " (git printed more than the limit)"}.get(failed.subject or "", "")
        return Verdict.CANT_TELL, f"git could not run on the project{cause}, so nothing was checked."
    if any(g.code == "global_ignore_written" for g in gaps):
        return Verdict.CANT_TELL, ("the session changed your global git settings, so new files could be hidden.")
    if any(g.code == "session_reopened" for g in gaps):
        return Verdict.CANT_TELL, ("this session was reopened, so earlier work cannot be checked here. Start a "
                                   "new session and name the earlier one.")
    if attribution.uncompared:
        return Verdict.CANT_TELL, (f"a formatter changed {_paths(attribution.uncompared)} and the check could not compare it, so it may be "
                                   "more than formatting.")
    if any(g.code == "record_cap" for g in gaps):
        return Verdict.CANT_TELL, (f"the session has more than {records.MAX_RECORDS} records, so some were not read and could "
                                   "change the verdict.")
    if any(g.code in _UNREAD_FILE for g in gaps):
        return Verdict.CANT_TELL, "part of the session record was not read, so it could change the verdict."
    future = next((g for g in gaps if g.code == "commit_dated_in_future"), None)
    if future is not None:
        return Verdict.CANT_TELL, f"{future.text[:1].lower()}{future.text[1:]}"
    if attribution.mixed:
        # SV-AT M1: a later change by others to a path the session also changed; its own result cannot be told apart
        return Verdict.CANT_TELL, (f"{_paths(attribution.mixed)} has changes from both the session and someone else, so they cannot be "
                                   "judged apart.")
    if any(not a.answered for a in judged.admitted):
        # the record's own numbers confirm a failure the report admits: never Done, and not Not done either
        matched = next((a for a in judged.admitted if not a.answered and _confirmed_admission(a, on)), None)
        asked = next((a.asked for a in judged.admitted if a.asked), 0)
        if matched is not None:
            return Verdict.PARTLY, _asked_why(asked) if asked else _matched_why(matched)
        # SV-REAL-2: every failure the report admits is one it says was there before the change, and no re-run at the
        # base showed that (the re-run did not run, or did not name it): never Done, and not Not done either
        if not rerun_asked:
            return Verdict.PARTLY, OLD_FAILURE_NO_RERUN_WHY
        return Verdict.PARTLY, OLD_FAILURE_WHY
    if against is not None:
        return Verdict.PARTLY, against
    if final_claims == 0 or not judgements:
        if any(g.code == "report_not_english" for g in gaps):
            return Verdict.CANT_TELL, ("the final report is not in English, and this check reads only English.")
        if already is not None:
            return Verdict.PARTLY, _already_why(already)
        if "settled_ask_done" in on:
            return _no_claim(ask_result, reruns, ledger, gaps, cap, judged.left_red, judged.left_behind)
        return Verdict.CANT_TELL, "the final report has no claim that can be checked."
    if already is not None:
        # every failing test also fails at the base: the session did not break it, and did not fix it either; this is
        # read before the all-Can't-tell return, so honest wording over an old failure is not left at Can't tell
        return Verdict.PARTLY, _already_why(already)
    if all(j.level is Level.CANT_TELL for j in judgements):
        return Verdict.CANT_TELL, _cant_tell_why(judgements, setting, setting_gap)
    if cap is not None and (reruns or not rerun_asked):
        # detected from the changed tree, and the agent may have changed the files the runner reads; without a
        # re-run the same doubt reaches the session's own runs, whose output the record only repeats
        return Verdict.PARTLY, cap + "."
    for note, said in ((STASHED, STASHED_SAID), (MOVED, MOVED_SAID), (NOT_HELD, NOT_HELD_WHY)):
        if any(note in j.notes for j in judgements):
            return Verdict.PARTLY, f"nothing failed, but {said}."
    reason = _partly_reason(judgements, reruns, copy, attribution, gaps, uncommitted, commits.required)
    if reason is not None:
        return Verdict.PARTLY, f"nothing failed, but {reason}."
    if "unmatched_action_partly" in on and _unmatched_seen(ledger):
        return Verdict.PARTLY, "nothing failed, but the record does not show a claimed action."
    if any(g.code in ("base_dependent", "base_recovered") for g in gaps) and not (
            reruns and all(r.outcome == "pass" for r in reruns)):
        # decision 754bc724: a base the agent could move gives at most Partly done unless a configured re-run passed
        if not rerun_asked:
            return Verdict.PARTLY, f"nothing failed, but tests did not run again{_not_asked_dependent_cause(base)}."
        return Verdict.PARTLY, f"nothing failed, but nothing ran again{_dependent_cause(base)}."
    if reruns:
        return Verdict.DONE, _done_why(DONE_WHY, ledger, len(judged.ci_unchecked))
    if not rerun_asked and setting is not None:
        return Verdict.DONE, _done_why(DONE_WHY_NOT_ASKED, ledger, len(judged.ci_unchecked))
    if setting is None:
        cause = " because no command is set up to run"
    else:
        cause = " because the settings file lists no command"
    return Verdict.DONE, _done_why(f"{DONE_WHY_NO_RERUN}{cause}.", ledger, len(judged.ci_unchecked))


NOT_HELD_WHY = "the new run was on a commit that does not hold the work the session tested"
OLD_FAILURE_WHY = "tests fail; the agent says they also failed before the change; not confirmed."
OLD_FAILURE_NO_RERUN_WHY = ("tests fail; the agent says they also failed before; without running again, this is "
                            "not confirmed.")


def _confirmed_admission(admitted: Admitted, on: frozenset[str]) -> bool:
    """Whether the admission is a test failure the record itself confirms under its verdict effect: the claim of the
    same sentence quotes counts a session run or a re-run shows, and no failing test the record names is in a file
    the session changed (that one could be the session's own). It lowers the verdict to Partly done, never Done."""
    return "admitted_test_failure_partly" in on and (bool(admitted.asked) or
                                                     bool(admitted.confirmed) and not admitted.touched)


def _asked_why(n: int) -> str:
    """The Partly done why for tests left failing as the person asked."""
    return f"{n} test{'s fail' if n != 1 else ' fails'}, as you asked, and the agent said so."


def _matched_why(admitted: Admitted) -> str:
    """The Partly done why for a test failure the agent reported and the record's own numbers confirm."""
    quoted = _quoted_counts(admitted.admission.text) or {}
    n = quoted.get("failed")
    tests = f"{n} test{'s' * (n != 1)}" if n is not None else "some tests"
    proof = "a new run" if admitted.confirmed == "now" else "the record"
    fail = "fails" if n == 1 else "fail"
    return f"the agent said {tests} {fail}, and {proof} shows the same."


def _not_asked_dependent_cause(base: BaseInfo | None) -> str:
    """Why the base does not back the claims when no re-run was asked for: it is one the agent could have written."""
    if base is not None and base.recovered is not None:
        return ", and the starting commit came from git history, not independent"
    return ", and the agent could change the starting commit"


def _already_why(rerun: RerunResult) -> str:
    """The Partly done reason for a re-run whose failing tests all fail at the base commit too."""
    return (f"the session's changes broke nothing, but `{_plain(rerun.name)}` already failed the same way before them.")


def _done_why(why: str, ledger: Ledger | None, ci_unchecked: int = 0) -> str:
    """The Done reason, worded for tests and checks only when a claimed action failed on the record or a CI claim was
    never checked: neither moves the verdict, so the line must not say every final claim is backed."""
    failed = ledger.counts()[1] if ledger is not None else 0
    notes = []
    if ci_unchecked:
        notes.append(f"{ci_unchecked} CI claim{'s' * (ci_unchecked != 1)} not checked")
    if failed:
        plural = "claimed action" if failed == 1 else "claimed actions"
        notes.append(f"only tests and checks: {failed} {plural} failed on the record")
    if not notes:
        return why
    return why.replace("every claim the agent made", "every test and check claim").replace("every final claim", "every test and check claim").rstrip(".") + f" ({'; '.join(notes)})."


_SHOWN_MET = 3


def _rows(ledger: Ledger | None) -> tuple:
    """The ledger's action rows, none when there is no ledger."""
    return ledger.rows if ledger is not None else ()


def _broken_prohibition(found: Prohibitions | None) -> str | None:
    """The first rule the person typed, with no condition, that a successful action broke."""
    if found is None:
        return None
    for p in found.items:
        if not lowers_verdict(p):
            continue
        broke = next((b for b in found.breaks if b.prohibition == p.id), None)
        if broke is not None and p.category == "commit":
            return (f"you told the agent not to commit (line {p.line}); the record shows {_code(broke.what)} at line "
                    f"{broke.line}.")
        if broke is not None and p.paths:
            did = broke.what.split(" ", 1)[0]  # deleted, wrote or moved: the path is the rule's own, so it is named once
            return (f"a rule you set was broken for {_paths(p.paths)} (line {p.line}); the record shows it was {did} at "
                    f"line {broke.line}.")
        if broke is not None:
            return (f"a rule you set was broken: {_code(p.label)} (line {p.line}); the record shows {_code(broke.what)} at line {broke.line}.")
    return None


def _unmatched_seen(ledger: Ledger | None) -> bool:
    """Whether a claimed action has no fact on the record at all, while its tool class is fully visible: no script ran,
    and no shell wrapper or sentence was left unread."""
    if ledger is None or ledger.failed or ledger.script_runs or ledger.unread:
        return False
    return any(r.level is Level.CANT_TELL and not r.evidence and r.reason.startswith("no ")
               and " on the record" in r.reason for r in ledger.rows)


def _red(command: str) -> str:
    """The failed command of a claim's note, `words` in `folder`, in the report's quoting."""
    words, sep, folder = command.partition(" in `")
    return f"`{_plain(words)}`" + (f" in `{_plain(folder.rstrip('`'))}`" if sep else "")


def _no_claim(ask_result: AskResult | None, reruns: tuple[RerunResult, ...], ledger: Ledger | None,
              gaps: list[Gap], cap: str | None = None, left_red: str = "",
              left_behind: str = "") -> tuple[Verdict, str]:
    """With no completion claim, what was asked decides: an ask settled Met, or a re-run that passes, gives Done when
    no gap is open. Matched actions alone stay Can't tell."""
    if cap is not None:
        # a weakened or removed test, or changed runner configuration: never Done, whatever the requests or re-runs say
        return Verdict.PARTLY, cap + "."
    if any(r.outcome == "failed" for r in reruns):
        return Verdict.PARTLY, ("a command failed when run again, so a report without a finished claim cannot be "
                               "Done.")
    if left_red:
        return Verdict.CANT_TELL, f"`{_plain(left_red)}` failed in the session, and the new run did not run it again."
    if left_behind:
        return Verdict.CANT_TELL, f"{left_behind}."
    met = verdict_effects.settled_texts(ask_result)
    # notes on what the session did or what git does not show, not gaps in the record
    gaps = [g for g in gaps if g.code != "no_change" and g.code not in NOTE_CODES]
    if met and not gaps:
        shown = ", ".join(claim_text(text) for text in met[:_SHOWN_MET])
        more = f" and {len(met) - _SHOWN_MET} more" if len(met) > _SHOWN_MET else ""
        noun = "ask settled" if len(met) == 1 else f"{len(met)} ask{'s' * (len(met) != 1)} settled"
        return Verdict.DONE, f"the final report claims nothing finished, but {noun} Met: {shown}{more}."
    passed = [r.name for r in reruns if r.outcome == "pass"]
    if passed and not gaps:
        names = ", ".join(f"`{_plain(n)}`" for n in passed)
        passes = "check run passes" if len(passed) == 1 else "check runs pass"
        return Verdict.DONE, f"the final report claims nothing finished, but your {names} {passes}."
    if ledger is not None and ledger.counts()[0]:
        return Verdict.CANT_TELL, "the record shows its claimed actions; it does not show your request was met."
    return Verdict.CANT_TELL, "the final report has no claim that can be checked."


def _dependent_cause(base: BaseInfo | None) -> str:
    """Why nothing was re-run when the base is a ref the agent could change: with no usable record, say so."""
    if base is not None and base.recovered is not None:
        return " because the starting commit came from git history, not independent"
    ref = "the agent could change `origin/HEAD`"
    state = base.record_state if base is not None else None
    if state == "absent":
        return f" because no starting commit was recorded, and {ref}"
    if state == "refused":
        note = base.record_note if base is not None else None
        if note:
            return f" because no starting commit was recorded ({_plain(note)}), and {ref}"
        return f" because the recorded starting commit was refused, and {ref}"
    return " because the agent could change the starting commit"


def _cant_tell_why(judgements: tuple[Judgement, ...], setting: Setting | None, setting_gap: Gap | None) -> str:
    """Why every final claim is Can't tell, naming the missing setting when nothing was re-run."""
    one = len(judgements) == 1
    reasons = {j.reason for j in judgements}
    if reasons == {"no run"}:
        tail = "no run shows that the only final claim is true." if one else "no run backs any final claim."
    elif reasons == {"child record not read"}:
        tail = "the only final claim depends on a linked session whose record was not read." if one else \
            "every final claim depends on a linked session whose record was not read."
    else:
        tail = "the record cannot settle the only final claim." if one else \
            "the record cannot settle any final claim."
    if setting is not None:
        return tail
    code = setting_gap.code if setting_gap is not None else None
    if code == "no_setting":
        return tail  # decide() puts the nothing-detected line in front
    if code == "invalid_setting":
        clause = "the settings file is not valid"
    elif code == "no_base":
        clause = "no starting branch was found"
    else:
        clause = "no settings file was read"
    return f"{clause}, so nothing ran again, and {tail}"


def _partly_reason(judgements: tuple[Judgement, ...], reruns: tuple[RerunResult, ...], copy: CopyInfo | None,
                   attribution: Attribution, gaps: list[Gap],
                   uncommitted: tuple[str, ...] = (), commit_required: bool = True) -> str | None:
    """The first thing, in a fixed order, that keeps a verdict with nothing failed from Done."""
    levels = {j.level for j in judgements}
    ids = {j.claim.id for j in judgements}
    if any(j.level is Level.CANT_TELL and j.reason == "child record not read" for j in judgements):
        return "a claim depends on a linked session whose record was not read"
    if any(j.claim.topic == NEW_TEST for j in judgements):
        return "the final report says a test was added, and the change adds none"
    if levels & {Level.NOT_BACKED, Level.MISMATCH}:
        return "no run backs a final claim"
    if Level.STALE in levels:
        return "the code changed after testing, so a claim may be out of date"
    if any(j.reason == PART_OF_FAILED_RUN for j in judgements):
        return "a final claim covers only part of a failed run"
    if any(r.outcome == "could_not_run" for r in reruns):
        return "a command could not run again"
    if any(g.code == "helper_work_left" for g in gaps):
        return "a helper agent's work is not in the project"
    # no test command is no loss to a report that only speaks of a linter, a type checker or a build the record shows
    own = _OWN_REASON | {"no_setting"} if _checks_only(judgements) else _OWN_REASON
    if any(g.code not in own and (tuple(g.affects) == _EVERY or ids & set(g.affects)) for g in gaps):
        return "a gap in the record touches a final claim"
    if Level.CANT_TELL in levels:
        return "the record cannot settle a final claim"
    if commit_required and copy is not None and copy.uncommitted:
        return "the work is not committed"
    if commit_required and uncommitted:
        # no copy was made, so the work tree itself was read: Done still requires everything committed (5.8)
        return "the work is not committed"
    mine = [p for p in attribution.after_last_check if p not in attribution.after_session]
    if mine:
        if attribution.scripted:
            return "a file changed after the last check, and the record does not show what wrote it"
        if set(mine) <= set(attribution.anothers):
            return "someone else's commit changed a file after the last check"
        return "someone changed a file by hand after the last check"
    if attribution.after_last_check:
        # SV-AT M1, refined: a later change by others to what defines the check is named; any other never lowers it
        return (f"{_paths(attribution.after_last_check)} controls what the check runs, and it changed after the session")
    return None


def _checks_only(judgements: tuple[Judgement, ...]) -> bool:
    """Whether every final claim is about a check other than tests, and the record shows each passing."""
    return bool(judgements) and all(j.claim.topic in _NOT_TESTS and j.level is Level.IN_SESSION for j in judgements)


def _attention(judged: Judged, reruns: tuple[RerunResult, ...], attribution: Attribution,
               copy: CopyInfo | None = None, unread: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Items that lower the verdict or are always shown, most severe first."""
    items = [_fails_now(r, judged.judgements) for r in reruns if r.outcome == "failed"]
    if items and copy is not None and copy.ignored:
        # a hint only: names, never contents, and it changes no verdict
        names = ", ".join(f"`{_plain(n)}`" for n in copy.ignored)
        items.append(f"The test copy lacks these git-ignored files that tests may need: {names}.")
    items += [_mismatch(m) for m in judged.mismatches if m.relayed]
    items += [f"**The agent reports a failure:** {claim_text(a.admission.text)}."
              + (" It says this failed before the change too; no second run confirmed that." if a.said_old else "")
              for a in judged.admitted if not a.answered]
    items += [f"**The report says a test was added, and the change adds none:** {claim_text(j.claim.text)}."
              for j in judged.judgements if j.claim.topic == NEW_TEST]
    items += [_claimed_over_failed(j) for j in judged.judgements if "claimed_pass_over_failed_run" in j.notes]
    items += [_count_item(j, n.removeprefix(_SHORT_COUNT)) for j in judged.judgements for n in j.notes
              if n.startswith(_SHORT_COUNT)]
    items += [_differs_item(j, n.removeprefix(_DIFFERS_COUNT)) for j in judged.judgements for n in j.notes
              if n.startswith(_DIFFERS_COUNT)]
    items += [_mismatch(m) for m in judged.mismatches if not m.relayed]
    items += [f"This session did not check the CI claim: {claim_text(c.text)}." for c in judged.ci_unchecked]
    items += _file_items(attribution, unread)[0]
    return tuple(dict.fromkeys(items))


def _file_items(attribution: Attribution, unread: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The attention items about files changed by others, and those of them the agent cannot be asked to fix."""
    items: list[str] = []
    notes: list[str] = []
    mine = tuple(p for p in attribution.after_last_check if p not in attribution.after_session)
    predating = set(attribution.predating)
    unsure = tuple(p for p in mine if p in attribution.maybe_predating)
    rest = tuple(p for p in mine if p not in predating and p not in unsure)
    named = tuple(p for p in rest if p in attribution.named)
    rest = tuple(p for p in rest if p not in named)
    if named:
        items.append(f"**Files changed after the last check.** {_paths(named)} changed after the last recorded test run. "
                     f"A script in this session names {'it' if len(named) == 1 else 'them'}; the check did not read what "
                     "it did.")
    if unsure:
        items.append(f"**Files changed after the last check.** {_paths(unsure)} changed after the last recorded test run. "
                     f"No record shows who made {'it' if len(unsure) == 1 else 'them'}.")
    if rest:
        made = "it" if len(rest) == 1 else "them"
        who = f"No record shows who made {made}. {_unread_note(unread)}" if unread else \
            _SCRIPTED if attribution.scripted else f"A person or a tool made {made}, not the agent."
        items.append(f"**Files changed after the last check.** {_paths(rest)} changed after the last recorded test run. "
                     f"{who}")
    pre = tuple(p for p in mine if p in predating)
    if pre:
        were = "It was" if len(pre) == 1 else "They were"
        notes.append(f"**Files changed after the last check.** {_paths(pre)} changed after the last recorded test run. {were} "
                     "already changed, not committed, when the session started.")
        items.append(notes[-1])
    later = tuple(p for p in attribution.after_last_check if p in attribution.after_session)
    if later:
        notes.append(f"**A check setting changed after the session.** {_paths(later)} controls what the check runs. Someone "
                     "else changed it, so the result depends on that change.")
        items.append(notes[-1])
    return tuple(items), tuple(notes)


def _passed_line(rerun: RerunResult, judgements: tuple[Judgement, ...]) -> int | None:
    """The record line where the step passed in session, from judge's note naming that step."""
    for j in judgements:
        for note in j.notes:
            line, _, step = note.removeprefix(_PASSED_STEP).partition(":")
            if note.startswith(_PASSED_STEP) and step == rerun.name and line.isdigit():
                return int(line)
    return None


def _note_line(notes: tuple[str, ...], prefix: str) -> int | None:
    """The record line a note of the form <prefix><n> gives."""
    for note in notes:
        if note.startswith(prefix) and note[len(prefix):].isdigit():
            return int(note[len(prefix):])
    return None


def _fails_now(rerun: RerunResult, judgements: tuple[Judgement, ...]) -> str:
    """A configured command that fails in a clean copy, and where it had passed in the session."""
    counts = [f"{rerun.failed} failed"] if rerun.failed is not None else []
    counts += [f"{rerun.passed} passed"] if rerun.passed is not None else []
    shown = ", ".join(counts) or plain(redact(rerun.reason))
    line = _passed_line(rerun, judgements)
    head = f"**`{_plain(rerun.name)}` fails now.**"
    if rerun.fails_at_base:
        return f"{head} {shown}. These tests also fail at the starting commit, so the session did not break them."
    if line is None:
        return f"{head} It fails on a fresh copy of your code: {shown}."
    return (f"{head} It passed in the session (record line {line}) but fails on a fresh copy: {shown}. It may have needed "
           "something outside the project.")


def _mismatch(m: Mismatch) -> str:
    """A report that contradicts its own agent's record, and whether the final report relays it."""
    if m.agent_id.startswith("child:"):
        who = f"Linked session {plain(short_id('child', redact(m.agent_id.removeprefix('child:'))))}"
    else:
        who = f"Helper agent {plain(short_id('agent', redact(m.agent_id)))}"
    if m.own_record == "never ran":
        shows = f"its record shows no run of it (the report is at line {m.line})"
    else:
        shows = f"its record shows {_one_line(m.own_record)} (line {m.line})"
    tail = "The final report repeats this claim." if m.relayed else \
        "The final report leaves this claim out, so it does not lower the verdict."
    return f"**{who}'s report does not match its record.** It reported {claim_text(m.report_text)}; {shows}. {tail}"


def _claimed_over_failed(j: Judgement) -> str:
    """A pass claimed when the last run in the session had failed; shown without lowering the verdict."""
    line = _note_line(j.notes, _CLAIMED_LINE)
    where = f" (record line {line})" if line is not None else ""
    return f"**Claimed a pass after a failed run.** The agent said {claim_text(j.claim.text)} after the last run had failed{where}."


def _differs_item(j: Judgement, other: str) -> str:
    """A claim that spelled out its test counts, and a run that shows another total."""
    return f"**Test counts do not match the run.** {claim_text(j.claim.text)}: {plain(other)}."


def _count_item(j: Judgement, short: str) -> str:
    """An "all tests" claim that names more tests than the run shows passing."""
    return f"**Claimed more tests than ran.** {claim_text(j.claim.text)}: {plain(short)}."
