"""Judge: changes after a run, and the report mismatches."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .attribution import is_writer
from .judge_data import _ALL_PASS, _DENIED, _EXPECTED_RED, _NEVER_RAN, _QUIET_PREFIXES, _QUIET_WORDS
from .judge_errexit import _plain
from .judge_text import _counts, _unlisted_option
from .judge_types import _Run
from .model import RECORD_ONLY, Claim, Event, Kind, Mismatch, Status
from .readonly import unlisted
from .shell import SimpleCommand, git_subcommand, is_absolute, native_path, runner_topic, same_path
from .stale import git_effect, new_branch_here
from .text import inline, redact, scrub

_STILL = json.loads(Path(__file__).with_name("data").joinpath("nothing_changed.json").read_text(encoding="utf-8"))
_UNCHANGED = re.compile(_STILL["unchanged_line"])
_UNCHANGED_TOO = re.compile(_STILL["other_lines"])
_CACHE_FILE = re.compile(_STILL["cache_files"])


class _Change:
    def _staler(self, run: _Run, bound: int) -> str | None:
        """The first change to the repo's code after the run (its own later commands too) and before the claim; a
        background command started before the run that may still be writing counts as one."""
        if (open_ := self._background_open(run, bound)) is not None:
            return open_
        for event in self.events:
            if event.seq >= bound:
                break
            if event.seq >= run.event.seq:
                change = self._change(event, bound, run)
                if change is not None:
                    return change
        return None

    def _written(self) -> frozenset[str]:
        """The repo paths the session changed: its edits, the files its shell commands write, and the paths git shows
        changed from the base to the working tree when that is known."""
        if self.written is None:
            found = set(self.repo.changed or ())
            for event in self.events:
                if event.kind is Kind.EDIT and event.status is not Status.FAILED:
                    path = self._in_repo(event.detail.get("path"), None)
                    if path is not None:
                        found.add(path)
                elif event.kind is Kind.SHELL:
                    for command in self._commands(event):
                        found.update(p for w in command.writes if (p := self._in_repo(w, command.cwd)) is not None)
            self.written = frozenset(found)
        return self.written

    def _touched(self, rerun) -> bool:
        """Whether a failing test of the re-run is in a file the session changed, so it is not an old failure."""
        files = {name.partition("::")[0] for name, status in rerun.per_test if status == "fail"}
        return not files or bool(files & self._written())

    def _background_open(self, run: _Run, bound: int) -> str | None:
        """A command started in the background before the run, not read-only and not finished before the run began: it
        may write after the run, and the record shows no write to place it. None when none."""
        for event in self.events:
            if event.seq >= run.event.seq:
                break
            if event.kind is not Kind.SHELL or event.agent_id != run.event.agent_id:
                continue
            tool = event.tool_use_id
            done = tool is not None and any(
                m.kind is Kind.MARKER and m.detail.get("subtype") == "background_done" and m.tool_use_id == tool
                and m.agent_id == event.agent_id and m.seq < run.event.seq for m in self.events)
            if done:
                continue
            for command in self._commands(event):
                argv = _plain(command.argv, self.steps)
                if not argv or not (command.background or event.detail.get("background")):
                    continue
                writes = any(self._in_repo(w, command.cwd) is not None for w in command.writes)
                plain_run = runner_topic(argv) in ("test", "lint", "typecheck") and _unlisted_option(argv) is None
                quiet = any(argv[:len(q)] == q for q in _QUIET_PREFIXES) \
                    or bool(_QUIET_WORDS & set(argv))
                if writes or is_writer(command.argv) or (unlisted(argv) is not None and not plain_run and not quiet):
                    return (f"`{inline(redact(' '.join(command.argv)))}`, started in the background at record line {event.source.line}, may have written after the run")
        return None

    def _last_change(self, bound: int) -> int:
        """The seq of the last event before bound that changed the repo's code; -1 when none did."""
        return next((e.seq for e in reversed(self.events) if e.seq < bound and self._change(e, bound) is not None),
                    -1)

    def _change(self, event: Event, bound: int, run: _Run | None = None) -> str | None:
        """How the event changed the repo's code, as the report says it; a run's own pipeline is not after it."""
        line = event.source.line
        if event.kind is Kind.EDIT and event.status is not Status.FAILED:
            path = self._in_repo(event.detail.get("path"), None)
            if path is not None:
                return f"edited `{inline(redact(scrub(path)[0]))}` at record line {line}"
        elif event.kind is Kind.SHELL:
            commands = self._commands(event)
            if run is not None and event.seq == run.event.seq:
                # the run's own pipeline writes while it runs; only what follows the pipeline is after it
                end = next((i for i in range(run.index, len(commands)) if commands[i].connector != "|"),
                           len(commands))
                commands = commands[end + 1:]
            for command in commands:
                if self._only_caches(command) or self._formatted_nothing(command, event, bound):
                    continue
                path = next((p for w in command.writes if (p := self._in_repo(w, command.cwd)) is not None), None)
                if path is not None:
                    return f"wrote `{inline(redact(scrub(path)[0]))}` at record line {line}"
                if is_writer(command.argv) and self._inside_repo(command.cwd):
                    # a formatter, package manager or generator rewrites files the way an edit does
                    return f"ran `{inline(redact(' '.join(command.argv)))}` at record line {line}"
                sub = git_subcommand(command.argv)
                if sub is not None and self._git_changes(command, sub, event, bound) \
                        and not (run is not None and self._back_on_the_tested_commit(command, sub, event, run)):
                    return f"ran `git {inline(redact(sub))}` at record line {line}"
        return None

    def _git_changes(self, command: SimpleCommand, sub: str, event: Event, bound: int) -> bool:
        """Whether a git command may have changed the repo's code; HEAD moves count only when the tree changed."""
        effect = git_effect(command.argv, sub, command.cwd, self.root)
        if effect == "moves_head" and new_branch_here(command.argv, sub) and self._commits_too(event):
            return False  # no file changes, and HEAD's tree differs afterwards because this call commits
        return effect == "changes" or (effect == "moves_head" and not self._same_tree(event, bound))

    def _only_caches(self, command: SimpleCommand) -> bool:
        """Whether the command removes caches and nothing git shows as changed."""
        if command.argv[:1] != ("rm",) or self.repo.changed is None:
            return False
        targets = [w.rstrip("/").replace("\\", "/") for w in command.argv[1:] if not w.startswith("-")]
        if not targets or not all(t.rsplit("/", 1)[-1] in _STILL["caches"] or _CACHE_FILE.search(t) for t in targets):
            return False
        return not any(part in _STILL["caches"] for path in self.repo.changed for part in path.split("/"))

    def _formatted_nothing(self, command: SimpleCommand, event: Event, bound: int) -> bool:
        """Whether a formatter's whole output says it left every file as it was: the call's only writing command,
        exit 0, and no line of another kind."""
        if not any(list(command.argv[:len(f)]) == f for f in _STILL["formatters"]) or command.writes:
            return False
        if event.detail.get("exit_code") != 0 or event.detail.get("background") \
                or len(self._commands(event)) != 1:
            return False
        lines = [ln.strip() for ln in self._run_output(event, bound).splitlines() if ln.strip()]
        return any(_UNCHANGED.match(ln) for ln in lines) \
            and all(_UNCHANGED.match(ln) or _UNCHANGED_TOO.match(ln) for ln in lines)

    def _back_on_the_tested_commit(self, command: SimpleCommand, sub: str, event: Event, run: _Run) -> bool:
        """Whether a move to another commit (a checkout, a pull after the pull request was merged) ends where the
        work was: the tested work was committed after the run, and HEAD's tree is that commit's tree now.
        A commit that holds only part of the work leaves the rest uncommitted, which the verdict says by itself."""
        if sub not in _STILL["moves"] \
                or git_effect(command.argv, sub, command.cwd, self.root) != "moves_head" \
                or any(w in ("-f", "--force", "--") or w.startswith(("-X", "--strategy")) for w in command.argv):
            return False
        commits = [e.seq for e in self.events if e.seq > run.event.seq and e.kind is Kind.SHELL and self._commits_too(e)]
        # every commit came before the move: one made with it or after it sits on wherever the move went
        if not commits or max(commits) >= event.seq:
            return False
        try:
            return self.repo.on_commit_since(run.event.timestamp) is True
        except Exception:  # noqa: BLE001 - an unanswerable question is a change, the safe side
            return False

    def _commits_too(self, event: Event) -> bool:
        """Whether the call also runs `git commit`."""
        return any(git_subcommand(c.argv) == "commit" for c in self._commands(event))

    def _inside_repo(self, cwd: str | None) -> bool:
        """Whether a command's folder is known and is the repo or under it."""
        if cwd is None or not is_absolute(cwd) or "\x00" in cwd:
            return False
        here = native_path(cwd)
        return same_path(os.path.normpath(here), self.root) or same_path(os.path.realpath(here), self.real_root) \
            or self._under(cwd) is not None

    def _in_repo(self, path, cwd: str | None) -> str | None:
        """The repo-relative path when path resolves inside the repo and git does not ignore it."""
        if not isinstance(path, str) or not path or "\x00" in path:
            return None
        base = native_path(cwd) if cwd is not None and is_absolute(cwd) else self.root
        relative = self._under(os.path.join(base, native_path(path)))
        if relative is None:
            return None
        if relative not in self.ignored:
            try:
                self.ignored[relative] = bool(self.repo.is_ignored(relative))
            except Exception:  # noqa: BLE001 - an unanswerable path counts as a change, the safe side
                self.ignored[relative] = False
        return None if self.ignored[relative] else relative

    def _same_tree(self, event: Event, bound: int) -> bool:
        """Whether HEAD's tree is known and equal at the event and at the next later moment up to the claim."""
        later = next((e.timestamp for e in self.events if event.seq < e.seq <= bound and e.kind not in RECORD_ONLY
                      and e.timestamp > event.timestamp),
                     None)
        if not event.timestamp or later is None:
            return False
        before, after = self._tree(event.timestamp), self._tree(later)
        return before is not None and before == after

    def _tree(self, when: str) -> str | None:
        """HEAD's tree at a time, asked once; None when unknown."""
        if when not in self.trees:
            try:
                self.trees[when] = self.repo.head_tree_at(when)
            except Exception:  # noqa: BLE001 - an unanswerable time is an unknown tree, the safe side
                self.trees[when] = None
        return self.trees[when]

    def _mismatches(self, reports: dict[str, list[Claim]], relayed: set[tuple[str, str]]) -> tuple[Mismatch, ...]:
        """Each readable agent's report claims its own runs do not back: never ran, failed, or could not run."""
        found: list[Mismatch] = []
        for agent, report_claims in reports.items():
            if not self._readable(agent):
                continue
            for claim in report_claims:
                targets = self._targets(claim.topic)
                if not targets:
                    continue  # "all" with nothing configured names no command to look for
                runs = self._runs(targets, claim.event_seq, agent)
                if not runs and self._maybe_run(agent, claim.event_seq) is not None:
                    continue  # a command the tables do not know may be the run: the record cannot tell
                if not runs:
                    own, line = "never ran", self.by_seq[claim.event_seq].source.line
                else:
                    outcome, code = self._outcome(runs[-1], claim.event_seq)
                    command, _ = self._shown(runs[-1])
                    if outcome == "never_ran":
                        own = f"{command} exited {code} ({_NEVER_RAN[code]})"
                    elif outcome == "fail" and claim.scope != "subset" and not self._meant_red(claim, runs[-1]):
                        output = self._run_output(runs[-1].event, claim.event_seq)
                        own = f"{command} exit {code}" if code is not None else \
                            f"{command} output shows {_counts(output)}"
                    else:
                        continue
                    line = runs[-1].event.source.line
                mismatch = Mismatch(agent, claim.text, own, line, (claim.topic, agent) in relayed)
                if mismatch not in found:
                    found.append(mismatch)
        return tuple(found)

    def _meant_red(self, claim: Claim, red: _Run) -> bool:
        """Whether a helper's red run was meant: its report calls the failure expected and claims no all-pass, a later
        whole run of the project passes with no test or setting changed in between, and code was written between the
        two. The words alone clear nothing."""
        report = str(self.by_seq[claim.event_seq].detail.get("text") or "")
        said = any(_EXPECTED_RED.search(s) and not _DENIED.search(s) for s in re.split(r"(?<=[.!?])\s+|\n", report))
        if not said or _ALL_PASS.search(claim.text):
            return False
        end = self.events[-1].seq + 1
        cleared = next((c for f, c, _, _ in self._clearing(self._runs(self._targets(claim.topic), end), end)
                        if (f.event.seq, f.index) == (red.event.seq, red.index)), None)
        return cleared is not None and not cleared.narrowed and any(
            e.kind is Kind.EDIT and e.status is not Status.FAILED and self._source_path(e.detail.get("path"))
            for e in self.events if red.event.seq < e.seq < cleared.event.seq)

    def _last_check(self) -> str | None:
        """The time of the last linked SHELL event running a configured command."""
        bound = self.events[-1].seq + 1 if self.events else 0
        runs = self._runs(self._targets("all"), bound) if self.steps else []
        return runs[-1].event.timestamp if runs else None
