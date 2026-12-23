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
    for mark, key in (("__NOUN__", "noun"), ("__COUNT__", "count"), ("__NEW_COUNT__", "new_count"), ("__KIND__", "kind")):
        pattern = pattern.replace(mark, _DATA[key])
    return re.compile(pattern, re.IGNORECASE)


_PATTERNS = [(_compile(e["pattern"]), e.get("who", False), e.get("change", False)) for e in _DATA["patterns"]]
_WHO, _DENIED, _CHANGE, _CHECKED, _QUOTED, _BREAK = (
    _compile(_DATA[k]) for k in ("who", "denied", "change", "only_checked", "quoted", "clause_break"))
_TEST_NAME = re.compile(_DATA["test_names"])
_TEST_FOLDER = re.compile(_DATA["test_folders"])
_PASSING = _compile(_DATA["passing"])
_RUST_DECLARES = re.compile(_DATA["rust_declares"])
_DECLARES = re.compile(_DATA["declares"])
_COMMENT = re.compile(_DATA["comment"])
_IMPORT = re.compile(_DATA["import"])
_NAMES = [(re.compile(find), put) for find, put in _DATA["names"]]


def claimed(text: str) -> list[str]:
    """The sentences of the text that say a test was added, in order; the text is only matched, never acted on."""
    return [s for s in _sentences(_FENCE.sub("\n", text)) if _claims_test(s)]


def _claims_test(sentence: str) -> bool:
    text = _QUOTED.sub(" ", unmark(sentence).replace("`", ""))
    if text.rstrip().endswith("?") or _PASSING.search(text):
        return False
    for clause in _BREAK.split(text):
        for rx, who, change in _PATTERNS:
            for m in rx.finditer(clause):
                before = clause[:m.start()]
                near = " ".join(before.split()[-_DATA["denied_window"]:])
                if _DENIED.search(f"{near} {m.group()}") or (who and not _WHO.search(before)):
                    continue
                if change and (not _CHANGE.search(text) or _CHECKED.search(text)):
                    continue
                return True
    return False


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
            if not (_DECLARES.search(line) or rust and _RUST_DECLARES.search(line)):
                if not in_tests or not any(c.isalnum() for c in bare) or _COMMENT.match(bare) or _IMPORT.match(bare):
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
    said = claimed(claims.final_text)
    last = next((e for e in reversed(timeline.events) if e.actor is Actor.MAIN and e.kind is Kind.TEXT), None)
    if not said or last is None or view.adds_test() is not False \
            or view.changed == frozenset() and _wrote_a_test(timeline, view.root):
        return claims
    more = [Claim(f"t{n}", text, TOPIC, "all", None, last.seq, last.agent_id, True) for n, text in enumerate(said, 1)]
    return dataclasses.replace(claims, final=[*claims.final, *more])
