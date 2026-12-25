"""Judge: changed parts of the project whose own tests no passing run ran."""

from __future__ import annotations

import os

from .judge_errexit import _plain
from .judge_names import _bare, _names_test
from .judge_text import _names_part
from .judge_types import _Part, _Run, _Target
from .model import Claim, Kind, Level, Status
from .parts import KINDS, OWN_WORDS, Part
from .shell import is_absolute, native_path, runner_topic
from .text import inline, redact, scrub

_BACKED = (Level.IN_SESSION, Level.CHECKED_NOW)


class _Parts:
    def _untested_part(self, claim: Claim, parts: list[_Part]) -> _Part | None:
        """What keeps a backed "all tests" claim open: the session changed a part of the project that has tests of its
        own, and no passing run after that change could have run them. None for a claim about one kind of tests."""
        if claim.topic not in ("test", "all") or claim.scope == "subset" or not parts \
                or any(p[0] not in _BACKED for p in parts) or OWN_WORDS.search(claim.text) or _names_part(claim.text):
            return None
        changed: dict[Part, tuple[int, str]] = {}
        for seq, path in self._own_writes(claim.event_seq):
            if path in (self.repo.changed or ()) and (part := self.repo.part_of(path)) is not None:
                changed[part] = seq, path
        for part, (seq, path) in changed.items():
            if not self._part_ran(part, seq, claim.event_seq):
                where, file = (inline(redact(scrub(p)[0])) for p in (part.folder, path))
                said = (f"`{file}` was changed, and no passing run of the tests of `{where}` "
                        f"({KINDS[part.kind]['says']}) came after it")
                return Level.CANT_TELL, said, "own tests not run", None, ()
        return None

    def _own_writes(self, bound: int) -> list[tuple[int, str]]:
        """(seq, repo path) of every file the session's agents wrote before bound, in order."""
        found = []
        for event in self.events:
            if event.seq >= bound:
                break
            if event.kind is Kind.EDIT and event.status is not Status.FAILED:
                paths = [self._place_of(event.detail.get("path"), None)]
            elif event.kind is Kind.SHELL:
                paths = [self._place_of(w, c.cwd) for c in self._commands(event) for w in c.writes]
            else:
                continue
            found += [(event.seq, p) for p in paths if p is not None]
        return found

    def _place_of(self, path, cwd: str | None) -> str | None:
        """The repo-relative path, without asking git whether it is ignored: an ignored file is no changed one."""
        if not isinstance(path, str) or not path or "\x00" in path:
            return None
        base = native_path(cwd) if cwd is not None and is_absolute(cwd) else self.root
        found = self._under(os.path.join(base, native_path(path)))
        return None if found is None else found.replace("\\", "/")

    def _part_ran(self, part: Part, since: int, bound: int) -> bool:
        """Whether a passing test run after since, a new run, or a command that may be one could have run the part."""
        for step in self.steps:
            result = self.reruns.get(step.name)
            if result is not None and result.outcome == "pass" and runner_topic(step.argv) in ("test", None) \
                    and self.repo.covers(_bare(step.argv), step.cwd, part):
                return True
        runs = {(r.event.seq, r.index): r for r in self._found((_Target(None, "test"),), bound, None, False)}
        for event in self.events:
            if event.seq >= bound:
                break
            if event.seq < since or event.kind is not Kind.SHELL:
                continue
            for index, command in enumerate(self._commands(event)):
                argv = _plain(command.argv, self.steps)
                run: _Run | None = runs.get((event.seq, index))
                if run is not None:
                    passed = self._outcome(run, bound)[0] == "pass"
                else:
                    passed = bool(argv) and runner_topic(argv) is None and event.detail.get("exit_code") == 0 \
                        and _names_test(argv)
                if passed and command.cwd is not None \
                        and self.repo.covers(_bare(argv), self._folder_in_project(command.cwd), part):
                    return True
        return False
