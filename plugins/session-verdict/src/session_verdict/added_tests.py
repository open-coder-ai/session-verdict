"""A final report that says a test was added, over a change that holds none.

The claim is read from the report's sentences (data/claimed_tests.json, English only) and held against the lines the
change adds, from the starting commit to the working tree. It can only take a Done away: a claim the change bears out,
or one that cannot be compared, gets no judgement. Best-effort: any new line of substance in a test file counts, so it
does not tell whether that test is about what the report names.
"""
from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from .claims import _FENCE, Claims, _sentences
from .gitrepo import Hunk
from .judge_types import RepoView
from .model import Actor, Claim, Kind, Status, Timeline
from .text import unmark

TOPIC = "new_test"
EVIDENCE = "the change adds no new or longer test"
_DATA = json.loads(Path(__file__).with_name("data").joinpath("claimed_tests.json").read_text(encoding="utf-8"))


def _compile(pattern: str) -> re.Pattern:
    """A pattern with its parts filled in, matched without regard to case."""
    for name, part in _DATA["parts"].items():
        pattern = pattern.replace(f"__{name}__", part)
    return re.compile(pattern, re.IGNORECASE)


_VERB = _compile(_DATA["verb"] + "(?:" + _DATA["object"] + "|" + _DATA["case"] + ")")
_COVERED, _NAMED = ([_compile(p) for p in _DATA[k]] for k in ("covered", "named"))
_LABEL = _compile(_DATA["label"])
_WITH, _PASSIVE, _BARE_PASSIVE = (_compile(_DATA[k]) for k in ("with", "passive", "bare_passive"))
_OWN_START, _OWN_CLAUSE, _OWN_AGAIN, _OWN_NAMED, _FIRST, _ELSEWHERE = (
    _compile(_DATA[k]) for k in ("own_start", "own_clause", "own_again", "own_named", "first_person", "elsewhere"))
_DENIED, _QUOTED, _BREAK = (_compile(_DATA[k]) for k in ("denied", "quoted", "clause_break"))
_TEST_NAME = re.compile(_DATA["test_names"])
_TEST_FOLDER = re.compile(_DATA["test_folders"])
_PASSING = _compile(_DATA["passing"])
_RUST_DECLARES = re.compile(_DATA["rust_declares"])
_DECLARES = re.compile(_DATA["declares"])
_COMMENT = re.compile(_DATA["comment"])
_IMPORT = re.compile(_DATA["import"])
_NAMES = [(re.compile(find), put) for find, put in _DATA["names"]]


def claimed(text: str, first_person_only: bool = False) -> list[str]:
    """The sentences of the text in which the agent says its own work added a test, in order; the text is only
    matched, never acted on. first_person_only: nothing was changed, so only "I" or "we" speaks of this session."""
    return [s for s in _sentences(_FENCE.sub("\n", text), whole=True) if _claims_test(s, first_person_only)]


def _claims_test(sentence: str, first_person_only: bool) -> bool:
    if len(sentence) > _DATA["max_sentence_chars"]:  # pasted data, not a report: the patterns are not run over it
        return False
    text = _QUOTED.sub(" ", unmark(sentence).replace("`", ""))
    text = _LABEL.sub("", text, count=1)  # "Tests: added ...": a listed label leaves the words the agent's own
    if text.rstrip().endswith("?") or _PASSING.search(text) or _ELSEWHERE.search(text):
        return False
    for clause in filter(None, (c.strip() for c in _BREAK.split(text))):
        if first_person_only and not _FIRST.search(clause):
            continue
        for m in _matches(clause):
            near = " ".join(clause[:m.start()].split()[-_DATA["denied_window"]:])
            if not _DENIED.search(f"{near} {m.group()}"):
                return True
    return False


def _own(clause: str, at: int) -> bool:
    """Whether what stands before `at` leaves the agent as the one doing it: the clause starts there or with "I", or
    an "and" goes on from such a start. A colon after something else gives the words to that."""
    before = clause[:at]
    return bool(_OWN_START.search(before) or _OWN_NAMED.search(before)
                or ":" not in before and _OWN_CLAUSE.search(clause) and _OWN_AGAIN.search(before))


def _matches(clause: str):
    """Each place in the clause that reads as a claim."""
    yield from (m for m in _VERB.finditer(clause) if _own(clause, m.start()))
    for rx in (*_COVERED, *_NAMED):
        yield from rx.finditer(clause)
    if _OWN_CLAUSE.search(clause):
        yield from _WITH.finditer(clause)
    if m := _BARE_PASSIVE.search(clause):
        yield m
    for m in _PASSIVE.finditer(clause):
        before = clause[:m.start()]
        if not before.strip() or re.fullmatch(r"(?:also|and)[\s,]+", before, re.IGNORECASE) \
                or _OWN_CLAUSE.search(clause) and re.search(r"(?:,|\band)\s+$", before):
            yield m


def _is_test_file(path: str) -> bool:
    pure = PurePosixPath(path)
    if pure.name in _DATA["not_tests"] or pure.suffix.lower() in _DATA["not_test_suffixes"]:
        return False
    return any(map(_TEST_FOLDER.search, pure.parts[:-1])) or _TEST_NAME.match(pure.name) is not None


def _shape(line: str) -> str:
    """A line with test names and blanks taken out, so a renamed, moved or reformatted test is not a new one."""
    for find, put in _NAMES:
        line = find.sub(put, line)
    return "".join(line.split())


def adds_test(hunks: Sequence[Hunk]) -> bool:
    """Whether the change adds a line of substance to a test file, or a line that declares a test anywhere."""
    gone = "\n".join(_shape(line) for h in hunks for line in h.removed)
    for hunk in hunks:
        in_tests = _is_test_file(hunk.path)
        rust = hunk.path.endswith(".rs")
        for line in hunk.added:
            bare = line.strip()
            declares = _DECLARES.search(line) or rust and _RUST_DECLARES.search(line)
            substance = any(c.isalnum() for c in bare) and not (_COMMENT.match(bare) or _IMPORT.match(bare))
            if not declares and not (in_tests and substance):
                continue
            if _shape(bare) not in gone:
                return True
    return False


def _wrote_a_test(timeline: Timeline, root: str) -> bool:
    """Whether the record shows an edit or a write of a test file."""
    top = root.replace("\\", "/").rstrip("/") + "/"
    return any(_is_test_file(str(e.detail.get("path") or "").replace("\\", "/").removeprefix(top))
               for e in timeline.events if e.kind is Kind.EDIT and e.status is not Status.FAILED)


def with_claims(claims: Claims, timeline: Timeline, view: RepoView) -> Claims:
    """The claims, with one added for each sentence that says a test was added when the change adds none. Nothing is
    said when the change could not be compared, nor when it is empty although the record shows a test being written:
    the starting commit was then taken after that work."""
    untouched = view.changed == frozenset() and not any(
        e.kind is Kind.EDIT and e.status is not Status.FAILED for e in timeline.events)
    said = claimed(claims.final_text, first_person_only=untouched)
    last = next((e for e in reversed(timeline.events) if e.actor is Actor.MAIN and e.kind is Kind.TEXT), None)
    if not said or last is None or view.adds_test() is not False \
            or view.changed == frozenset() and _wrote_a_test(timeline, view.root):
        return claims
    more = [Claim(f"t{n}", text, TOPIC, "all", None, last.seq, last.agent_id, True) for n, text in enumerate(said, 1)]
    return dataclasses.replace(claims, final=[*claims.final, *more])
