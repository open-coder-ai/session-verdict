"""Judge: a green run that names the folders holding every test file, after a red run of the same tests."""
from __future__ import annotations

import dataclasses
import os
import posixpath

from .judge_types import _Run
from .shell import is_absolute, native_path, runner_words, same_path
from .testout import summarize

_QUIET = ("-v", "-q", "-vv", "--verbose", "--quiet")


def _under(path: str, folders: frozenset[str]) -> bool:
    return any(path.startswith(f"{f}/") for f in folders)


class _Folders:
    def _spelled(self, runs: list[_Run], bound: int) -> list[_Run]:
        """The runs, with a pytest pass that names its folders read without them when it answers every earlier
        red run: every test file lies in them, every failure the red run named does too, and no fewer tests passed than
        the red run ran. Its words without the folders are what the later rules compare."""
        out, failed = [], []
        for run in runs:
            outcome = self._outcome(run, bound)[0]
            if outcome == "fail":
                failed.append(run)
            elif outcome == "pass" and failed and not run.outside and (form := self._folder_form(run)) \
                    and all(self._answers(red, run, form[1], bound) for red in failed):
                run = dataclasses.replace(run, narrowed=False, whole=form[0])
            out.append(run)
        return out

    def _folder_form(self, run: _Run) -> tuple[tuple[str, ...], frozenset[str]] | None:
        """_without_folders for a run started at the repo's top."""
        cwd = self._commands(run.event)[run.index].cwd
        if cwd is None or not is_absolute(cwd) or not same_path(os.path.normpath(native_path(cwd)), self.root):
            return None
        return self._without_folders(self._argv(run))

    def _without_folders(self, argv: tuple[str, ...]) -> tuple[tuple[str, ...], frozenset[str]] | None:
        """(the words without the folders, the folders) for a pytest command that names only folders, with no option
        but plain verbosity, when they hold every test file."""
        words = runner_words(argv)
        if words[:1] == ("pytest",):
            rest = words[1:]
        elif words[1:3] == ("-m", "pytest"):
            rest = words[3:]
        else:
            return None
        names = [w for w in rest if w not in _QUIET]
        if not names or any(w.startswith("-") or w.endswith(".py") or "::" in w for w in names):
            return None
        folders = frozenset(posixpath.normpath(w) for w in names)
        every = self.repo.test_files()
        if not every or not all(_under(t, folders) for t in every):
            return None
        return (*argv[:len(argv) - len(rest)], *(w for w in rest if w in _QUIET)), folders

    def _answers(self, red: _Run, green: _Run, folders: frozenset[str], bound: int) -> bool:
        """Whether the folders hold every failure the red run named and the green run passed at least as many tests."""
        before = summarize(self._run_output(red.event, bound))
        names = [name for name, status in before.per_test.items() if status == "fail"]
        ran = (before.passed or 0) + (before.failed or 0) + (before.errors or 0)
        if not names or not ran or not all(_under(n.partition("::")[0], folders) for n in names):
            return False
        return (summarize(self._run_output(green.event, bound)).passed or 0) >= ran
