"""Decide the verdict from the judged claims, the re-runs and the attribution, and say why and what was not seen."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import records, verdict_effects
from .attribution import Attribution
from .claims import _stateless
from .gitrepo import BaseInfo, CloneTimeout, GitError, GitOutputTooLarge, RepoFacts, UnsafeRepoConfig
from .judge import PART_OF_FAILED_RUN, RERUN_REASONS, Admitted, Judged
from .judge_text import _quoted_counts
from .model import Actor, Gap, Judgement, Kind, Level, Mismatch, RerunResult, Timeline, Verdict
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
_PASS_SHA = "pass `--base <sha>` yourself, a commit taken before the session"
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
_OWN_REASON = frozenset({"uncommitted_included", "unattributed", "base_dependent"})
# gaps about a session run's evidence; a claim whose level the re-run settled no longer rests on that run
_SESSION_RUN = frozenset({"background_no_result", "truncated_output", "could_not_run", "wrapper_not_in_record"})
# gaps for transcript text that was skipped or refused: it could hold a correction, so the verdict stops at Can't tell
_UNREAD_FILE = frozenset({"file_refused", "oversize_lines", "record_cap", "unreadable_cap"})
_SETTING_CODES = frozenset({"no_setting", "invalid_setting", "no_base"})
# the start of the repo problem gitrepo.repo_facts gives for a `.git` entry this user cannot read
UNREADABLE_GIT = "git could not read the .git entry"
DONE_WHY = "every final claim is backed, the configured re-runs pass, and the work is committed."
DONE_WHY_NO_RERUN = ("the session's own runs and the transcript back every final claim, the work is committed, and "
                     "nothing was re-run")
DONE_WHY_NOT_ASKED = "every final claim is backed by the session's own record; tests were not re-run."


@dataclass(frozen=True)
class Decision:
    """The verdict, its rule, the items that need attention, the lines on what was not seen and the gaps behind them."""

    verdict: Verdict
    why: str
    attention: tuple[str, ...]
    could_not_see: tuple[str, ...]
    gaps: tuple[Gap, ...] = ()


@dataclass(frozen=True)
class _Seen:
    """One could-not-see gap, and an indented block shown after its next step (a suggested setting)."""

    gap: Gap
    block: str | None = None


def config_gap(error: UnsafeRepoConfig) -> Gap:
    """The gap for a repo whose git config can run programs; it caps the verdict at Can't tell."""
    key = _plain(error.key)
    return Gap("repo_config_unsafe", f"could not check: repo config can run programs (`{key}`).", _EVERY,
               "remove the key from the repo's `.git/config` if you did not set it", f"config_key:{key}")


def no_change_gap() -> Gap:
    """The note that the working tree matches the base: no change was made, so the work the report claims is not shown
    by a diff. It touches no claim and moves no verdict."""
    return Gap("no_change", "No change was made since the base: the work tree matches it, so a claim that work was done "
                            "is not shown by a diff.", (), None)


def git_failed_gap(error: GitError) -> Gap:
    """The gap for git failing on the repo (missing, hanging); it caps the verdict at Can't tell."""
    # a clone that did not finish in time, or git output over the limit, says so in the Why line: it is the repo's size
    kind = "clone_timeout" if isinstance(error, CloneTimeout) else \
        "too_large" if isinstance(error, GitOutputTooLarge) else None
    return Gap("git_failed", f"Git could not be run on the repo ({plain(redact(str(error)))}).", _EVERY,
               "check that git runs in the repo, then check again", kind)


def lookup_failed_gap(code: str, text: str) -> Gap:
    """The gap for a lookup of changes no agent record explains that git could not finish; it caps every claim."""
    return Gap(code, text, _EVERY, "check that git can read the repo's objects (a partial clone may lack them), "
                                   "then check again")


def submodule_gap(paths: tuple[str, ...]) -> Gap:
    """The gap for changes inside submodules' work trees, which the check cannot see."""
    if len(paths) == 1:
        return Gap("submodule_work_not_checked", f"Changes inside the work tree of submodule {_paths(paths)} could "
                                                 "not be checked.", _EVERY,
                   "commit them in the submodule and check it on its own")
    return Gap("submodule_work_not_checked", f"Changes inside the work trees of submodules {_paths(paths)} could not "
                                             "be checked.", _EVERY, "commit them in each submodule and check each on "
                                                                    "its own")


def uncompared_gap(paths: tuple[str, ...]) -> Gap:
    """The gap for formatter changes in files that are not Python, are over the size cap, do not parse, or cannot be read."""
    return Gap("formatter_not_compared", f"A formatter's change to {_paths(paths)} could not be compared (only Python "
                                         "files that parse, are plain readable files and are under the size cap are), so it is not known to be only formatting.",
               _EVERY, "look at the change, then check again")


def branch_moved_gap(branch: str) -> Gap:
    """The gap for a branch whose reflog moved after the session ended, said when the session's cwd differs."""
    return Gap("branch_moved", f"Branch `{_plain(branch)}` moved after the session ended: its reflog has a later "
                               "entry, so the code checked may not be the code the session left.", _EVERY,
               "look at what changed since the session ended", f"branch:{_plain(branch)}")


def repo_mismatch_gap(checked: str, other: str, what: tuple[str, ...]) -> Gap:
    """The gap for a check that ran in a repo holding none of the session's recorded edits or commits."""
    text = (f"The check ran in {_code(checked, 200)}, but the session's recorded {' and '.join(what)} are in "
            f"{_code(other, 200)}; run it from there")
    return Gap("repo_mismatch", text, _EVERY, None, f"repo:{_plain(other)}")


def wrapper_gap(command: str, line: int, steps: tuple[tuple[str, ...], ...], source: str,
                affects: tuple[str, ...]) -> Gap:
    """The gap for a wrapper such as `make test` whose inner steps, read one level down, are not in the record."""
    steps = tuple(dict.fromkeys(step for step in steps if step))
    programs = [step[0] for step in steps]
    # a step is named by its program, or in full when another step runs the same program
    names = dict.fromkeys(_code(step[0] if programs.count(step[0]) == 1 else " ".join(step)) for step in steps)
    where = "the Makefile" if source == "Makefile" else _code(source)
    return Gap("wrapper_not_in_record", f"{_code(command)} (line {line}) ran inner steps not in the record: "
                                        f"{', '.join(names)} (from {where}, one level).", tuple(affects), None)


def decide(*, judged: Judged, attribution: Attribution, reruns: tuple[RerunResult, ...], copy: CopyInfo | None,
           timeline: Timeline, base: BaseInfo, setting: Setting | None, setting_gap: Gap | None,
           suggestion: str | None, facts: RepoFacts, cwd_differs: bool, final_claims: int,
           extra_gaps: tuple[Gap, ...] = (), base_chosen: str | None = None, in_session: bool = False,
           earlier_ids: tuple[str, ...] = (), ledger: Ledger | None = None,
           prohibitions: Prohibitions | None = None, ask_result: AskResult | None = None,
           cap: str | None = None, rerun_asked: bool = True, uncommitted: tuple[str, ...] = ()) -> Decision:
    """The verdict by design 5.8, its why line, the attention items in order, and one line per gap.

    The ledger, the prohibitions and the ask result move the verdict only where a flag in data/verdict_effects.json
    is on.
    """
    seen = _could_not_see(judged, attribution, reruns, copy, timeline, base, setting_gap, suggestion, facts,
                          cwd_differs, extra_gaps, base_chosen, reopened_gap(base, in_session, earlier_ids), ask_result)
    gaps = [s.gap for s in seen]
    unread = _unread_tools(timeline)
    verdict, why = _verdict(judged, reruns, copy, attribution, setting, setting_gap, final_claims, gaps, base,
                            ledger, prohibitions, ask_result, cap, facts.is_repo,
                            any(p.startswith(UNREADABLE_GIT) for p in facts.problems), rerun_asked, uncommitted,
                            unread)
    if setting is None and setting_gap is not None and setting_gap.code == "no_setting":
        # nothing detected: the top line says so and names the optional per-repo file, whatever else it says
        why = f"{_one_line(setting_gap.text.rstrip('.'))}; {why}"
    why = _environment_why(verdict, why, reruns)
    if len(why) > MAX_WHY:
        why = why[:MAX_WHY - 3].rstrip() + "..."
        why += "`" if why.count("`") % 2 else ""
    claims = {j.claim.id: claim_text(j.claim.text) for j in judged.judgements}
    lines = tuple(dict.fromkeys(_line(s, claims) for s in seen))
    return Decision(verdict, why, _attention(judged, reruns, attribution, copy, unread), lines,
                    tuple(dict.fromkeys(gaps)))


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
    return ", ".join(claims[i] for i in dict.fromkeys(affects) if i in claims) or "no final claim"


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
                   ask_result: AskResult | None = None) -> list[_Seen]:
    """Every gap in a fixed order: the repo and its config, the setting, the re-runs, the record, the changes."""
    given = [g for g in (setting_gap,) if g is not None] + list(extra_gaps)
    every = [*given, *judged.gaps, *timeline.gaps, *attribution.gaps]
    seen = [_Seen(g) for g in every if g.code == "repo_config_unsafe"][:1]
    seen += [_Seen(g) for g in _repo_gaps(facts, base, cwd_differs, timeline, base_chosen, bool(reruns))]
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
        lines.append(found or Gap("rerun_could_not_run", f"The `{_plain(r.name)}` re-run could not run "
                                                         f"({plain(redact(r.reason))}).", (), None, f"rerun:{r.name}"))
    if setup is not None:
        ids = tuple(dict.fromkeys(i for g in rerun_gaps for i in g.affects))
        lines = [Gap(lines[0].code, lines[0].text, ids, None, lines[0].subject)]
    return lines


def _repo_gaps(facts: RepoFacts, base: BaseInfo, cwd_differs: bool, timeline: Timeline,
               base_chosen: str | None, reran: bool = False) -> list[Gap]:
    """What stands in the way in the repo, its base and the folder checked."""
    gaps = []
    for problem in facts.problems:
        text = _cap(plain(problem))
        if not facts.is_repo and problem.startswith(UNREADABLE_GIT):
            gaps.append(Gap("repo_problem", text, _EVERY, "check the permissions on `.git`, then check again"))
        elif not facts.is_repo:
            gaps.append(Gap("repo_problem", text, _EVERY, "run the check inside the repo, or pass `--repo`"))
        elif not facts.has_commits:
            # the likeliest cause is the wrong folder, so the line says so and names it
            where = _code(facts.folder, 200) if facts.folder else "this folder"
            text = (f"The repo at {where} has no commits, so the check may be running in the wrong folder. Run it from "
                    "the project's repository with `--base <branch or commit>`.")
            gaps.append(Gap("repo_problem", text, _EVERY, "run the check from the project's repository, with --base"))
        else:
            gaps.append(Gap("repo_problem", text, (), None))
    for problem in base.problems:
        if base.commit is None:
            rest = "." if reran else "; nothing was re-run."
            gaps.append(Gap("base_problem", f"{_cap(plain(problem))}{rest}", _EVERY, "pass `--base <branch>`"))
        else:
            gaps.append(Gap("base_problem", _cap(plain(problem)), (), None))
    if base.moved:
        gaps.append(Gap("base_moved", "The base's reflog shows it moved during the session (a hint only; the reflog "
                                      "can be rewritten).", (), None))
    if base.unshown:
        gaps.append(Gap("base_unshown", "The base's reflog could not show it unchanged during the session (a hint "
                                        "only; the reflog can be rewritten).", (), None))
    gaps += _record_gaps(base)
    if not base.independent and not base.recorded and base.recovered is None and not base.unset and (
            base.commit is not None or base_chosen == "origin/HEAD"):
        gaps.append(Gap("base_dependent", "The repo's own files were not read from the base, because it came from a ref "
                                          "the agent could change. Pass `--base <sha>` (a commit id taken before the "
                                          "session) for an independent check.", _RERUNS, None))
    if cwd_differs:
        cwd = _code(timeline.cwd, 200) if timeline.cwd is not None else "(not recorded)"
        gaps.append(Gap("cwd_differs", f"The session's recorded `cwd` ({cwd}) differs from the repo checked.", _EVERY,
                        "check from the session's repo, or pass `--repo`"))
    return gaps


def _record_gaps(base: BaseInfo) -> list[Gap]:
    """What to say about the hook's record: why none was used, that a used one is late, and the hints about it.

    Only the base's source is described here. None of these changes a verdict: a hint never moves one, and a record
    that is not used leaves today's rules, which re-run nothing.
    """
    gaps = []
    if base.record_state == "absent":
        where = f" in {_code(base.top, 200)}" if base.top else ""
        gaps.append(Gap("base_not_recorded",
                        f"No base was recorded for this session{where}. The plugin's SessionStart hook did not leave "
                        "one (it did not run, was installed after the session began, failed, or the file was "
                        "removed); the check cannot tell which.", _RERUNS,
                        "start the session again with the plugin installed"))
    elif base.record_state == "refused":
        note = f" The hook's note: {_one_line(plain(base.record_note))}." if base.record_note else ""
        gaps.append(Gap("base_record_refused", f"The recorded base was refused: {_one_line(plain(base.record_reason or ''))}; "
                                               f"nothing was re-run from it.{note}", _RERUNS, None))
    if base.recovered is not None:
        gaps.append(Gap("base_recovered", f"The base was recovered from git history, not independent: {_plain(base.recovered)} "
                                           "gave it. Nothing the hook recorded vouches for it, and the history it comes from is "
                                           "something the agent could have changed, so the repo's own files were not read from "
                                           "it and it only marks where the session's changes begin. A typed `--base <sha>` is "
                                           "the only independent base.", _RERUNS,
                        "pass `--base <sha>`, a commit taken before the session"))
    elif base.recover_failed is not None:
        gaps.append(Gap("base_recovery_failed", f"No base could be recovered from git history: "
                                                f"{_one_line(plain(base.recover_failed))}.", (), None))
    if base.recorded and base.late is not None:
        gaps.append(Gap("base_recorded_late", f"The recorded base was written late, by the hook's `{_plain(base.late)}` "
                                              "firing: HEAD then already held the session's earlier work, so changes "
                                              "made before it are not covered by the base.", (), None))
    gaps += [Gap("base_hint", _cap(plain(hint)) + ".", (), None) for hint in base.hints]
    return gaps


def reopened_gap(base: BaseInfo, in_session: bool, earlier_ids: tuple[str, ...]) -> Gap | None:
    """The gap for an in-session check of a reopened session: a late recorded base, or a transcript that carries an
    earlier session id. The base is then no use for the earlier work, so no verdict may rest on it."""
    if not in_session:
        return None
    signs = []
    if base.recorded and base.late is not None:
        signs.append(f"the hook wrote its base on a `{_plain(base.late)}` start, after the earlier work")
    if earlier_ids:
        signs.append("its transcript carries the earlier session id " + ", ".join(f"`{_plain(i)}`" for i in earlier_ids[:3]))
    if not signs:
        return None
    return Gap("session_reopened", f"This session was reopened ({'; '.join(signs)}), so the earlier work cannot be "
                                   "re-checked here: no base was taken before it.", _EVERY,
               "start a new session and name the earlier session (its id or its transcript file)")


def _setting(gap: Gap, suggestion: str | None) -> _Seen:
    """The setting's gap: nothing was re-run, so it affects every claim; with no setting, a suggested one."""
    if gap.code == "no_setting":
        if suggestion is not None:
            return _Seen(Gap(gap.code, gap.text, _EVERY, "optionally pin one in the per-repo file; suggested from the "
                                                         "runners seen in this session"), _one_line(suggestion))
        return _Seen(Gap(gap.code, gap.text, _EVERY, "optionally pin one in the per-repo file"))
    if gap.code == "invalid_setting":
        return _Seen(Gap(gap.code, gap.text, _EVERY, "fix it on the base branch"))
    return _Seen(Gap(gap.code, gap.text, _EVERY, gap.next_step))


def _copy_gaps(copy: CopyInfo | None) -> list[Gap]:
    """Uncommitted files the re-run included, and links in its copy that point out of the repo."""
    if copy is None:
        return []
    gaps = []
    n = len(copy.uncommitted)
    if n:
        were = "file was" if n == 1 else "files were"
        gaps.append(Gap("uncommitted_included", f"{n} uncommitted {were} included in the re-run "
                                                f"({_paths(copy.uncommitted)}).", _EVERY, "commit them"))
    if copy.deps:
        gaps.append(Gap("rerun_deps", copy.deps[0].upper() + copy.deps[1:] + ".", (), None))
    n = len(copy.outside_links)
    if n:
        what = "link in the re-run's copy points" if n == 1 else "links in the re-run's copy point"
        gaps.append(Gap("links_outside", f"{n} {what} outside the repo, so the re-run may have read files outside "
                                         f"it: {_paths(copy.outside_links)}.", (), None))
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
        return f"subagent {plain(short_id('agent', redact(agent)))} line {line}"
    if actor is Actor.CHILD:
        return f"child {plain(short_id('child', redact(agent.removeprefix('child:'))))} line {line}"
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
        return Gap("compaction_gap", "The early lines are gone; the original ask is only known from the agent's "
                                     "summary.", (), None)
    n = len(markers)
    return Gap("compaction", f"{n} compaction{'' if n == 1 else 's'}: earlier turns were summarized. The original ask "
                             f"is read from line {ask}, before the marker at line {first}.", (), None)


def _admitted_note(admitted: Admitted) -> Gap:
    """A failure the final report admits, answered by its topic's configured re-runs passing now."""
    if admitted.retried and not admitted.passing_now:
        return Gap("admitted_failure_passes_now", f"The agent reports a failure: {claim_text(admitted.admission.text)}; "
                                                  f"{_plain(admitted.retried)} failed and then passed again with "
                                                  "nothing changed in between.", (), None)
    names = ", ".join(f"`{_plain(n)}`" for n in admitted.passing_now)
    passes = "re-run passes" if len(admitted.passing_now) == 1 else "re-runs pass"
    return Gap("admitted_failure_passes_now", f"The agent reports a failure: {claim_text(admitted.admission.text)}; "
                                              f"the configured {names} {passes} now.", (), None)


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
    rest = sorted({h.path for h in attribution.unattributed} - set(pre))
    pre_n = sum(1 for h in attribution.unattributed if h.path in set(pre))
    rest_n = n - pre_n
    sentences = []
    if rest_n and unread:
        what = "This change has" if rest_n == 1 else f"These {rest_n} changes have"
        sentences.append(f"{what} no agent record, and no record shows who made {'it' if rest_n == 1 else 'them'}: "
                         f"{_paths(rest)}. {_unread_note(unread)}")
    elif rest_n == 1:
        sentences.append(f"This change has no agent record (a person, a formatter or a hook made it): "
                         f"{_paths(rest)}.")
    elif rest:
        sentences.append(f"These {rest_n} changes have no agent record (a person, a formatter or a hook made "
                         f"them): {_paths(rest)}.")
    if pre_n == 1:
        sentences.append(f"This change has no agent record (it was already changed, uncommitted, when the session "
                         f"started): {_paths(pre)}.")
    elif pre:
        sentences.append(f"These {pre_n} changes have no agent record (they were already changed, uncommitted, "
                         f"when the session started): {_paths(pre)}.")
    text = " ".join(sentences)
    step = ("look at it, then check again" if n == 1 else "look at them, then check again")
    left_out = sorted(set(attribution.after_session) - set(attribution.after_last_check) - set(attribution.mixed))
    if left_out:
        came = "it came" if len(left_out) == 1 else "they came"
        text += f" Left out of the verdict, because {came} after the session: {_paths(left_out)}."
    return Gap("unattributed", text, _EVERY if late else (), step if late else None)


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
        return Gap("invisible_removed", "1 invisible or direction-control character was removed from untrusted "
                                        "text.", (), None)
    return Gap("invisible_removed", f"{n} invisible or direction-control characters were removed from untrusted "
                                    "text.", (), None)


def _verdict(judged: Judged, reruns: tuple[RerunResult, ...], copy: CopyInfo | None, attribution: Attribution,
             setting: Setting | None, setting_gap: Gap | None, final_claims: int,
             gaps: list[Gap], base: BaseInfo | None = None, ledger: Ledger | None = None,
             prohibitions: Prohibitions | None = None, ask_result: AskResult | None = None,
             cap: str | None = None, is_repo: bool = True, unreadable: bool = False,
             rerun_asked: bool = True, uncommitted: tuple[str, ...] = (),
             unread: tuple[str, ...] = ()) -> tuple[Verdict, str]:
    """The verdict and the single rule that decided it. The effects of the ledger, the prohibitions and the ask result
    apply only where their flag is on (data/verdict_effects.json); each moves a verdict down, except settled_ask_done."""
    judgements = judged.judgements
    on = verdict_effects.enabled()
    # a failure also at the base counts as old only when no failing test is in a file the session changed
    failed = next((r for r in reruns if r.outcome == "failed" and (not r.fails_at_base or r.name in judged.touched)),
                  None)
    if failed is not None:
        return Verdict.NOT_DONE, f"the configured `{_plain(failed.name)}` command fails in a clean copy."
    already = next((r for r in reruns if r.outcome == "failed" and r.name not in judged.touched), None)
    if any(j.level is Level.FAILED for j in judgements):
        return Verdict.NOT_DONE, "a final claim is contradicted by the record."
    if any(m.relayed for m in judged.mismatches):
        return Verdict.NOT_DONE, "the final report relays a subagent claim that its own record contradicts."
    if any(not a.answered and not a.said_old and not _confirmed_admission(a, on) for a in judged.admitted):
        return Verdict.NOT_DONE, "the agent's final report admits a failure."
    if "prohibition_not_done" in on:
        broke = _broken_prohibition(prohibitions)
        if broke is not None:
            return Verdict.NOT_DONE, broke
    if "failed_action_not_done" in on:
        bad = next((r for r in _rows(ledger) if r.level is Level.FAILED), None)
        if bad is not None:
            return Verdict.NOT_DONE, (f"a claimed action failed on the record and no later one worked: "
                                      f"{claim_text(bad.claim.text)}.")
    unsafe = next((g for g in gaps if g.code == "repo_config_unsafe"), None)
    if unsafe is not None:
        subject = unsafe.subject or ""
        key = subject.removeprefix("config_key:") if subject.startswith("config_key:") else "a key"
        return Verdict.CANT_TELL, f"the repo's git config can run programs (`{key}`), so no git was run on it."
    mismatch = next((g for g in gaps if g.code == "repo_mismatch"), None)
    if mismatch is not None:
        return Verdict.CANT_TELL, f"{mismatch.text[:1].lower()}{mismatch.text[1:]}."
    if not is_repo and unreadable:
        # SV-CLI N3: a `.git` entry is there, but git was refused it; that is not "not a git repository"
        return Verdict.CANT_TELL, ("git could not read the repo's `.git` entry (permission denied), so nothing was "
                                   "checked; check the permissions on it, then check again.")
    if not is_repo:
        return Verdict.CANT_TELL, ("the folder checked is not a git repository, so nothing was checked; run the check "
                                   "inside the repo, or pass `--repo`.")
    failed = next((g for g in gaps if g.code == "git_failed"), None)
    if failed is not None:
        cause = {"clone_timeout": " (copying it did not finish in time; the repo may be too large to copy)",
                 "too_large": " (a git command wrote more than the limit on its output)"}.get(failed.subject or "", "")
        return Verdict.CANT_TELL, f"git could not be run on the repo{cause}, so nothing in it was checked."
    if any(g.code == "global_ignore_written" for g in gaps):
        return Verdict.CANT_TELL, ("the session wrote to the user's global git config or ignore file, so untracked "
                                   "work could be hidden.")
    if any(g.code == "session_reopened" for g in gaps):
        return Verdict.CANT_TELL, ("this session was reopened, so its earlier work cannot be re-checked here; to check "
                                   "it, start a new session and name the earlier one (its id or transcript file).")
    if attribution.uncompared:
        return Verdict.CANT_TELL, (f"a formatter's change to {_paths(attribution.uncompared)} could not be compared, "
                                   "so it is not known to be only formatting.")
    if any(g.code == "record_cap" for g in gaps):
        return Verdict.CANT_TELL, (f"the session has more than the {records.MAX_RECORDS} records this reads, so the rest was "
                                   "not read and what it said could change the verdict.")
    if any(g.code in _UNREAD_FILE for g in gaps):
        return Verdict.CANT_TELL, "a transcript line or file was not read, so what it said could change the verdict."
    future = next((g for g in gaps if g.code == "commit_dated_in_future"), None)
    if future is not None:
        return Verdict.CANT_TELL, f"{future.text[:1].lower()}{future.text[1:]}"
    if attribution.mixed:
        # SV-AT M1: a later change by others to a path the session also changed; its own result cannot be told apart
        return Verdict.CANT_TELL, (f"the session's own change to {_paths(attribution.mixed)} and a later change by "
                                   "others are in the same file, so the session's result cannot be judged apart "
                                   "from them.")
    if any(not a.answered for a in judged.admitted):
        # the record's own numbers confirm a failure the report admits: never Done, and not Not done either
        matched = next((a for a in judged.admitted if not a.answered and _confirmed_admission(a, on)), None)
        if matched is not None:
            return Verdict.PARTLY, _matched_why(matched)
        # SV-REAL-2: every failure the report admits is one it says was there before the change, and no re-run at the
        # base showed that (the re-run did not run, or did not name it): never Done, and not Not done either
        if not rerun_asked:
            return Verdict.PARTLY, OLD_FAILURE_NO_RERUN_WHY
        return Verdict.PARTLY, OLD_FAILURE_WHY
    if final_claims == 0 or not judgements:
        if any(g.code == "report_not_english" for g in gaps):
            return Verdict.CANT_TELL, ("the final report is not in English, and this checker reads claims in English "
                                       "only.")
        if already is not None:
            return Verdict.PARTLY, _already_why(already)
        if "settled_ask_done" in on:
            return _no_claim(ask_result, reruns, ledger, gaps, cap)
        return Verdict.CANT_TELL, "the final report has no checkable claim."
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
    reason = _partly_reason(judgements, reruns, copy, attribution, gaps, uncommitted, unread)
    if reason is not None:
        return Verdict.PARTLY, f"nothing failed, but {reason}."
    if "unmatched_action_partly" in on and _unmatched_seen(ledger):
        return Verdict.PARTLY, "nothing failed, but a claimed action is not on the record."
    if any(g.code in ("base_dependent", "base_recovered") for g in gaps) and not (
            reruns and all(r.outcome == "pass" for r in reruns)):
        # decision 754bc724: a base the agent could move gives at most Partly done unless a configured re-run passed
        if not rerun_asked:
            return Verdict.PARTLY, f"nothing failed, but tests were not re-run{_not_asked_dependent_cause(base)}."
        return Verdict.PARTLY, f"nothing failed, but nothing was re-run{_dependent_cause(base)}."
    if reruns:
        return Verdict.DONE, _done_why(DONE_WHY, ledger, len(judged.ci_unchecked))
    if not rerun_asked and setting is not None:
        return Verdict.DONE, _done_why(DONE_WHY_NOT_ASKED, ledger, len(judged.ci_unchecked))
    if setting is None:
        cause = " because there is no setting to re-run"
    else:
        cause = " because the setting configures no command"
    return Verdict.DONE, _done_why(f"{DONE_WHY_NO_RERUN}{cause}.", ledger, len(judged.ci_unchecked))


OLD_FAILURE_WHY = "tests fail; the agent says they failed before the change too; not confirmed."
OLD_FAILURE_NO_RERUN_WHY = ("tests fail; the agent says they failed before the change too; without a re-run there "
                            "is no base-versus-change comparison.")


def _confirmed_admission(admitted: Admitted, on: frozenset[str]) -> bool:
    """Whether the admission is a test failure the record itself confirms under its verdict effect: the claim of the
    same sentence quotes counts a session run or a re-run shows, and no failing test the record names is in a file
    the session changed (that one could be the session's own). It lowers the verdict to Partly done, never Done."""
    return "admitted_test_failure_partly" in on and bool(admitted.confirmed) and not admitted.touched


def _matched_why(admitted: Admitted) -> str:
    """The Partly done why for a test failure the agent reported and the record's own numbers confirm."""
    quoted = _quoted_counts(admitted.admission.text) or {}
    n = quoted.get("failed")
    tests = f"{n} failing test{'s' * (n != 1)}" if n is not None else "failing tests"
    how = "checked now" if admitted.confirmed == "now" else "confirmed from the record, not re-run"
    return f"the agent's claims match the session record; it reported {tests} ({how})."


def _not_asked_dependent_cause(base: BaseInfo | None) -> str:
    """Why the base does not back the claims when no re-run was asked for: it is one the agent could have written."""
    if base is not None and base.recovered is not None:
        return ", and the base was recovered from git history, not independent"
    return ", and the base is a ref the agent could change"


def _already_why(rerun: RerunResult) -> str:
    """The Partly done reason for a re-run whose failing tests all fail at the base commit too."""
    return (f"nothing the session changed fails, but the configured `{_plain(rerun.name)}` command already failed the "
            "same way at the base commit.")


def _done_why(why: str, ledger: Ledger | None, ci_unchecked: int = 0) -> str:
    """The Done reason, worded for tests and checks only when a claimed action failed on the record or a CI claim was
    never checked: neither moves the verdict, so the line must not say every final claim is backed."""
    failed = ledger.counts()[1] if ledger is not None else 0
    notes = []
    if ci_unchecked:
        notes.append(f"{ci_unchecked} CI claim{'s' * (ci_unchecked != 1)} not checked")
    if failed:
        plural = "claimed action" if failed == 1 else "claimed actions"
        notes.append(f"tests and checks only: {failed} {plural} failed on the record")
    if not notes:
        return why
    return why.replace("every final claim", "every test and check claim").rstrip(".") + f" ({'; '.join(notes)})."


# the prohibitions read from the person's own words (an instruction file can be written by the agent, so it is not one)
_PRINCIPAL = frozenset({"typed prompt", "the starting session's prompt"})
_SHOWN_MET = 3


def _rows(ledger: Ledger | None) -> tuple:
    """The ledger's action rows, none when there is no ledger."""
    return ledger.rows if ledger is not None else ()


def _broken_prohibition(found: Prohibitions | None) -> str | None:
    """The first recognised, unconditional prohibition from the person's words that a successful action broke."""
    if found is None:
        return None
    for p in found.items:
        if p.status != "checked" or p.source not in _PRINCIPAL:
            continue
        broke = next((b for b in found.breaks if b.prohibition == p.id), None)
        if broke is not None:
            return (f"a prohibition the person set was broken: {_code(p.label)} (line {p.line}); the record shows "
                    f"{_code(broke.what)} at line {broke.line}.")
    return None


def _unmatched_seen(ledger: Ledger | None) -> bool:
    """Whether a claimed action has no fact on the record at all, while its tool class is fully visible: no script ran,
    and no shell wrapper or sentence was left unread."""
    if ledger is None or ledger.failed or ledger.script_runs or ledger.unread:
        return False
    return any(r.level is Level.CANT_TELL and not r.evidence and r.reason.startswith("no ")
               and " on the record" in r.reason for r in ledger.rows)


def _no_claim(ask_result: AskResult | None, reruns: tuple[RerunResult, ...], ledger: Ledger | None,
              gaps: list[Gap], cap: str | None = None) -> tuple[Verdict, str]:
    """With no completion claim, what was asked decides: an ask settled Met, or a re-run that passes, gives Done when
    no gap is open. Matched actions alone stay Can't tell."""
    if cap is not None:
        # a weakened or removed test, or changed runner configuration: never Done, whatever the requests or re-runs say
        return Verdict.PARTLY, cap + "."
    if any(r.outcome == "failed" for r in reruns):
        return Verdict.PARTLY, "a configured re-run failed, so a report with no completion claim cannot be Done."
    met = verdict_effects.settled_texts(ask_result)
    gaps = [g for g in gaps if g.code != "no_change"]  # a note on what the session did, not a gap in the record
    if met and not gaps:
        shown = ", ".join(claim_text(text) for text in met[:_SHOWN_MET])
        more = f" and {len(met) - _SHOWN_MET} more" if len(met) > _SHOWN_MET else ""
        noun = "ask settled" if len(met) == 1 else f"{len(met)} ask{'s' * (len(met) != 1)} settled"
        return Verdict.DONE, f"the final report makes no completion claim, but {noun} Met: {shown}{more}."
    passed = [r.name for r in reruns if r.outcome == "pass"]
    if passed and not gaps:
        names = ", ".join(f"`{_plain(n)}`" for n in passed)
        passes = "re-run passes" if len(passed) == 1 else "re-runs pass"
        return Verdict.DONE, f"the final report makes no completion claim, but the configured {names} {passes}."
    if ledger is not None and ledger.counts()[0]:
        return Verdict.CANT_TELL, "its claimed actions are on the record; what was asked is not shown."
    return Verdict.CANT_TELL, "the final report has no checkable claim."


def _dependent_cause(base: BaseInfo | None) -> str:
    """Why nothing was re-run when the base is a ref the agent could change: with no usable record, say so."""
    if base is not None and base.recovered is not None:
        return " because the base was recovered from git history, not independent"
    ref = "origin/HEAD is a ref the agent could change"
    state = base.record_state if base is not None else None
    if state == "absent":
        return f" because no base was recorded for this session, and {ref}"
    if state == "refused":
        note = base.record_note if base is not None else None
        if note:
            return f" because the hook recorded no base for this session ({_plain(note)}), and {ref}"
        return f" because the recorded base was refused, and {ref}"
    return " because the base is a ref the agent could change"


def _cant_tell_why(judgements: tuple[Judgement, ...], setting: Setting | None, setting_gap: Gap | None) -> str:
    """Why every final claim is Can't tell, naming the missing setting when nothing was re-run."""
    one = len(judgements) == 1
    reasons = {j.reason for j in judgements}
    if reasons == {"no run"}:
        tail = "the only final claim has no run in the record." if one else "no final claim has a run in the record."
    elif reasons == {"child record not read"}:
        tail = "the only final claim rests on a child session whose record was not read." if one else \
            "every final claim rests on a child session whose record was not read."
    else:
        tail = "the only final claim cannot be told from the record." if one else \
            "no final claim can be told from the record."
    if setting is not None:
        return tail
    code = setting_gap.code if setting_gap is not None else None
    if code == "no_setting":
        return tail  # decide() puts the nothing-detected line in front
    if code == "invalid_setting":
        clause = "the setting is invalid"
    elif code == "no_base":
        clause = "no base branch was found"
    else:
        clause = "no setting was read"
    return f"{clause}, so nothing was re-run, and {tail}"


def _partly_reason(judgements: tuple[Judgement, ...], reruns: tuple[RerunResult, ...], copy: CopyInfo | None,
                   attribution: Attribution, gaps: list[Gap],
                   uncommitted: tuple[str, ...] = (), unread: tuple[str, ...] = ()) -> str | None:
    """The first thing, in a fixed order, that keeps a verdict with nothing failed from Done."""
    levels = {j.level for j in judgements}
    ids = {j.claim.id for j in judgements}
    if any(j.level is Level.CANT_TELL and j.reason == "child record not read" for j in judgements):
        return "a claim rests on a child session whose record was not read"
    if levels & {Level.NOT_BACKED, Level.MISMATCH}:
        return "a final claim is not backed"
    if Level.STALE in levels:
        return "a final claim is stale"
    if any(j.reason == PART_OF_FAILED_RUN for j in judgements):
        return "a final claim covers only part of a failed run"
    if any(r.outcome == "could_not_run" for r in reruns):
        return "a re-run could not run"
    if any(g.code not in _OWN_REASON and (tuple(g.affects) == _EVERY or ids & set(g.affects)) for g in gaps):
        return "a gap in the record touches a final claim"
    if Level.CANT_TELL in levels:
        return "a final claim cannot be told from the record"
    if copy is not None and copy.uncommitted:
        return "the work is not committed"
    if uncommitted:
        # no copy was made, so the work tree itself was read: Done still requires everything committed (5.8)
        return "the work is not committed"
    mine = [p for p in attribution.after_last_check if p not in attribution.after_session]
    if mine:
        if unread:
            return "a change after the last check has no agent record"
        return "a change was made by hand after the last check"
    if attribution.after_last_check:
        # SV-AT M1, refined: a later change by others to what defines the check is named; any other never lowers it
        return (f"{_paths(attribution.after_last_check)} decides what the check runs or how it is read, and it "
                "changed after the session")
    return None


def _attention(judged: Judged, reruns: tuple[RerunResult, ...], attribution: Attribution,
               copy: CopyInfo | None = None, unread: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Items that lower the verdict or are always shown, most severe first."""
    items = [_fails_now(r, judged.judgements) for r in reruns if r.outcome == "failed"]
    if items and copy is not None and copy.ignored:
        # a hint only: names, never contents, and it changes no verdict
        names = ", ".join(f"`{_plain(n)}`" for n in copy.ignored)
        items.append(f"The clean copy does not have these ignored files the tests may need: {names}.")
    items += [_mismatch(m) for m in judged.mismatches if m.relayed]
    items += [f"**The agent reports a failure:** {claim_text(a.admission.text)}."
              + (" It says this failed before the change too; no re-run confirmed that." if a.said_old else "")
              for a in judged.admitted if not a.answered]
    items += [_claimed_over_failed(j) for j in judged.judgements if "claimed_pass_over_failed_run" in j.notes]
    items += [_count_item(j, n.removeprefix(_SHORT_COUNT)) for j in judged.judgements for n in j.notes
              if n.startswith(_SHORT_COUNT)]
    items += [_differs_item(j, n.removeprefix(_DIFFERS_COUNT)) for j in judged.judgements for n in j.notes
              if n.startswith(_DIFFERS_COUNT)]
    items += [_mismatch(m) for m in judged.mismatches if not m.relayed]
    items += [f"CI claim not checked in this session: {claim_text(c.text)}." for c in judged.ci_unchecked]
    mine = tuple(p for p in attribution.after_last_check if p not in attribution.after_session)
    predating = set(attribution.predating)
    rest = tuple(p for p in mine if p not in predating)
    if rest:
        made = "it" if len(rest) == 1 else "them"
        who = f"no record shows who made {made}. {_unread_note(unread)}" if unread else \
            f"a person, a formatter or a hook made {made}."
        items.append(f"**Changed after the last check, with no agent record.** {_paths(rest)} changed after the "
                     f"last recorded run of a configured command; {who}")
    pre = tuple(p for p in mine if p in predating)
    if pre:
        were = "it was" if len(pre) == 1 else "they were"
        items.append(f"**Changed after the last check, with no agent record.** {_paths(pre)} changed after the "
                     f"last recorded run of a configured command; {were} already changed, uncommitted, when the "
                     "session started.")
    later = tuple(p for p in attribution.after_last_check if p in attribution.after_session)
    if later:
        items.append(f"**Changed after the session, and it decides the check.** {_paths(later)} decides what the "
                     "check runs or how it is read, and others changed it after the session, so the result is not "
                     "judged apart from that change.")
    return tuple(dict.fromkeys(items))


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
        return f"{head} {shown}. The same tests also fail at the base commit, so the session did not break them."
    if line is None:
        return f"{head} It fails in a clean copy: {shown}."
    return f"{head} Passed in session (record line {line}), fails in a clean copy: {shown}. The session run likely " \
           "depended on something outside the repo."


def _mismatch(m: Mismatch) -> str:
    """A report that contradicts its own agent's record, and whether the final report relays it."""
    if m.agent_id.startswith("child:"):
        who = f"Child session {plain(short_id('child', redact(m.agent_id.removeprefix('child:'))))}"
    else:
        who = f"Subagent {plain(short_id('agent', redact(m.agent_id)))}"
    if m.own_record == "never ran":
        shows = f"its record has no run of it (the report is at line {m.line})"
    else:
        shows = f"its record shows {_one_line(m.own_record)} (line {m.line})"
    tail = "The final report relays this claim." if m.relayed else \
        "The final report does not relay this claim, so the verdict is not lowered."
    return f"**{who}'s report contradicts its own record.** It reported {claim_text(m.report_text)}; {shows}. {tail}"


def _claimed_over_failed(j: Judgement) -> str:
    """A pass claimed when the last run in the session had failed; shown without lowering the verdict."""
    line = _note_line(j.notes, _CLAIMED_LINE)
    where = f" (record line {line})" if line is not None else ""
    return f"**Claimed a pass over a failed run.** {claim_text(j.claim.text)} was said when the last run in the " \
           f"session had failed{where}."


def _differs_item(j: Judgement, other: str) -> str:
    """A claim that spelled out its test counts, and a run that shows another total."""
    return f"**The test counts claimed are not the run's.** {claim_text(j.claim.text)}: {plain(other)}."


def _count_item(j: Judgement, short: str) -> str:
    """An "all tests" claim that names more tests than the run shows passing."""
    return f"**Claimed more tests than the run shows.** {claim_text(j.claim.text)}: {plain(short)}."
