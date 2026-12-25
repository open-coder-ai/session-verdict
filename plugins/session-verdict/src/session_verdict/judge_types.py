"""Judge: the view of the repository, the answer and the run records."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .claims import Admission
from .model import Claim, Event, Gap, Judgement, Level, Mismatch
from .parts import Part
from .setting import Step


@dataclass(frozen=True)
class RepoView:
    """The repo as the judge sees it: its root, git's ignore rules, HEAD's tree at a time; None answers unknown."""

    root: str
    is_ignored: Callable[[str], bool | None]
    head_tree_at: Callable[[str], str | None]
    readable: bool = True
    changed: frozenset[str] | None = None  # paths changed from the base to the working tree; None when not known
    # every test file, now and at the base; None when not known
    test_files: Callable[[], frozenset[str] | None] = lambda: None
    # whether the starting commit already defines a test function; None when not known
    defined_before: Callable[[str], bool | None] = lambda _name: None
    # whether the change adds a test; None when not known
    adds_test: Callable[[], bool | None] = lambda: None
    # whether HEAD holds the work HEAD stood on from a run's call to its result; None when not known
    holds_work: Callable[[str, str | None], bool | None] = lambda _at, _until: None
    # the part of the project with tests of its own that a path belongs to; None when it has none or it is not known
    part_of: Callable[[str], Part | None] = lambda _path: None
    # whether a test command's words, run in a folder of the project, may run a part's tests
    covers: Callable[[tuple[str, ...], str | None, Part], bool] = lambda _words, _folder, _part: True
    # whether HEAD's tree is that of the newest commit made from a time on; None when not known
    on_commit_since: Callable[[str], bool | None] = lambda _when: None


@dataclass(frozen=True)
class Admitted:
    """An admitted failure and its topic's configured commands when they all pass when re-run now."""

    admission: Admission
    passing_now: tuple[str, ...]
    retried: str = ""
    old_failure: str = ""  # the command whose failing tests the sentence calls old, and that also fail at the base
    said_old: bool = False  # the report says the failure was there before the change; no re-run has shown it (SV-REAL-2)
    confirmed: str = ""  # "record" or "now": the same claim's quoted counts match a session run's or a re-run's
    touched: bool = False  # the record names a failing test in a file the session changed: it could be its own
    asked: int = 0  # how many tests fail as the person asked, all new in this session and counted by the report

    @property
    def answered(self) -> bool:
        """Whether the passing re-runs of its topic, the session's own passing retry, or a failure that is only the
        base commit's own, answer the admission."""
        return bool(self.passing_now) or bool(self.retried) or bool(self.old_failure)


@dataclass(frozen=True)
class Judged:
    """Final claims' judgements, self-contradicting reports, gaps, the last check and the admitted failures."""

    judgements: tuple[Judgement, ...]
    mismatches: tuple[Mismatch, ...]
    gaps: tuple[Gap, ...]
    last_check_time: str | None
    admitted: tuple[Admitted, ...] = ()
    touched: frozenset[str] = frozenset()  # re-runs whose failing tests the session changed: not an old failure
    ci_unchecked: tuple[Claim, ...] = ()  # CI claims the session never looked into: noted, not judged
    tested_at: int = -1  # the last passing whole run of the project, when every final claim is about tests
    left_red: str = ""  # a failed test run of the session that the re-run did not run again, as its command line
    left_behind: str = ""  # why the last test run tested work that is not what the re-run ran on


@dataclass(frozen=True)
class _Target:
    """What a topic is checked against: a configured command (or none), and the runner topic that also matches."""

    step: Step | None
    topic: str | None


@dataclass(frozen=True)
class _Run:
    """A SHELL event whose command at index matches a target; narrowed when extra positional arguments follow.

    launcher_option is the option of a launcher off its list that hides the run: the result of such a run is unproven.
    """

    event: Event
    index: int
    narrowed: bool
    launcher_option: str = ""
    function: str = ""
    outside: bool = False  # the command ran in a folder, or on paths, outside the repo: not a run of its tree
    elsewhere: bool = False  # positively another folder (a copy, outside): may be set aside by a project pass
    printed: bool = False  # no known test runner: a failing run because its output ends in a failing test summary
    whole: tuple[str, ...] = ()  # the words to compare, when the run named folders that hold the whole suite


# a target's answer: level, evidence, reason, the session run it rests on, notes
_Part = tuple[Level, str, str, "Event | None", tuple[str, ...]]
