"""Judge: the view of the repository, the answer and the run records."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .claims import Admission
from .model import Claim, Event, Gap, Judgement, Level, Mismatch
from .setting import Step


@dataclass(frozen=True)
class RepoView:
    """The repo as the judge sees it: its root, git's ignore rules, HEAD's tree at a time; None answers unknown."""

    root: str
    is_ignored: Callable[[str], bool | None]
    head_tree_at: Callable[[str], str | None]
    readable: bool = True


@dataclass(frozen=True)
class Admitted:
    """An admitted failure and its topic's configured commands when they all pass when re-run now."""

    admission: Admission
    passing_now: tuple[str, ...]
    retried: str = ""

    @property
    def answered(self) -> bool:
        """Whether the passing re-runs of its topic, or the session's own passing retry, answer the admission."""
        return bool(self.passing_now) or bool(self.retried)


@dataclass(frozen=True)
class Judged:
    """Final claims' judgements, self-contradicting reports, gaps, the last check and the admitted failures."""

    judgements: tuple[Judgement, ...]
    mismatches: tuple[Mismatch, ...]
    gaps: tuple[Gap, ...]
    last_check_time: str | None
    admitted: tuple[Admitted, ...] = ()
    ci_unchecked: tuple[Claim, ...] = ()  # CI claims the session never looked into: noted, not judged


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


# a target's answer: level, evidence, reason, the session run it rests on, notes
_Part = tuple[Level, str, str, "Event | None", tuple[str, ...]]
