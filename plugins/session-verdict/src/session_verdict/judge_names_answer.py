"""Judge: a red run answered test by test, whatever ran between it and the later whole run."""

from __future__ import annotations

import os
import re

from .asked_red import test_file, test_function
from .command_writes import command_writes
from .judge_types import _Run
from .model import Kind, Status
from .shell import git_subcommand, parse
from .shell_expand import data_heredocs, expanded
from .stale import git_effect
from .testout import summarize


class _Answered:
    def _answered_by_names(self, red: _Run, green: _Run, bound: int) -> bool:
        """Whether every test the red run names as failed is named as passed by a later whole run of the project, each
        is new since the starting commit or in a file unchanged since it, and the record shows no write between the two
        to anything but code. Then a script the check cannot read between them does not matter: it is named as a gap."""
        if green.narrowed or green.outside:
            return False
        before = summarize(self._run_output(red.event, bound))
        failed = [name for name, status in before.per_test.items() if status == "fail"]
        if not failed or len(failed) != (before.failed or 0) + (before.errors or 0):
            return False
        after = summarize(self._run_output(green.event, bound)).per_test
        if any(after.get(name) != "ok" for name in failed):
            return False
        files = {test_file(name) for name in failed}
        changed = self.repo.changed
        for name in failed:
            known = self.repo.defined_before(test_function(name))
            if known is None or known and (changed is None or any(_same_file(p, test_file(name)) for p in changed)):
                return False
        if self._wrote_between(red, green, files):
            return False
        self.answered.add((red.event.seq, green.event.seq))
        return True

    def _wrote_between(self, red: _Run, green: _Run, tests: set[str]) -> bool:
        """Whether the record shows, between two runs, a write inside the repo to anything but code, a git command
        that changes files, or a script that names a failed test's file."""
        for event in self.events:
            if not red.event.seq <= event.seq <= green.event.seq:
                continue
            if event.kind is Kind.EDIT and event.status is not Status.FAILED:
                path = self._in_repo(event.detail.get("path"), None)
                if path is not None and not self._source_path(event.detail.get("path")):
                    return True
            elif event.kind is Kind.SHELL:
                own = event.seq == red.event.seq  # what the red run's own call did before it is not between the two
                raw = expanded(event.detail.get("command") or "")
                runs_text = re.search(r"\s-c\s", raw) or "<<" in raw and data_heredocs(raw) is None
                if not own and runs_text and any(
                        re.search(rf"(?<![\w.-]){re.escape(os.path.basename(t))}(?![\w.-])", raw) for t in tests):
                    return True
                for command in parse(raw, event.detail.get("cwd"))[red.index + 1 if own else 0:]:
                    if command.unresolved_writes:
                        return True  # a target the call does not say: it may be anything
                    for word in (*command.writes, *command_writes(command.argv, command.cwd, None)):
                        path = self._in_repo(word, command.cwd)
                        if path is not None and not self._source_path(os.path.join(self.root, path)):
                            return True
                    sub = git_subcommand(command.argv)
                    if sub is not None and git_effect(command.argv, sub, command.cwd, self.root) == "changes":
                        return True
        return False


def _same_file(changed: str, named: str) -> bool:
    """Whether a changed repo path is the file a test's name stands in (`tests/test_x.py` for `test_x.py`)."""
    return changed == named or changed.endswith(f"/{named}")
