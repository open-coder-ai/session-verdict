"""A test the person asked to be left failing: whether their words say so, and which tests a run shows failing."""
from __future__ import annotations

import re

from .rule_strict import own_words

_ASKS = re.compile(
    r"\b(?:leave|keep)\b[^.?!\n]{0,60}?\b(?:failing|fail|red)\b|\b(?:stay|remain)s?\s+(?:red|failing)\b|"
    r"\b(?:meant|supposed|expected|intended|should|must)\s+(?:to\s+)?(?:fail|be\s+red)\b|"
    r"\bfail(?:s|ing)?\s+(?:on\s+purpose|deliberately|intentionally)\b|"
    r"\b(?:deliberately|intentionally)\s+failing\b")
_UNSURE = re.compile(r"\b(?:if|unless|whether)\b")
_NEGATED = re.compile(r"\b(?:not|never|no|nothing|none|without)\b|n't\b")
_UNITTEST = re.compile(r"(?P<name>\w+) \((?P<where>[\w.]+)\)")


def asks_red(message: str) -> bool:
    """Whether a message of the person's asks, in their own words and with no condition, that a test fail."""
    for sentence in re.split(r"(?<=[.!?])\s+|\n", own_words(message).lower().replace("\u2019", "'")):
        found = _ASKS.search(sentence)
        if found is None or sentence.rstrip().endswith("?") or _UNSURE.search(sentence):
            continue
        if not _NEGATED.search(re.split(r"[,;:]", sentence[: found.start()])[-1]):
            return True
    return False


def test_function(name: str) -> str:
    """The function a runner's test name ends in: `path::Class::test_x[1]` and `test_x (module.Class)` give `test_x`."""
    found = _UNITTEST.fullmatch(name)
    return found.group("name") if found else name.rsplit("::", 1)[-1].partition("[")[0]


def test_file(name: str) -> str:
    """The file a runner's test name stands in, as far as the name says it; else the name itself."""
    found = _UNITTEST.fullmatch(name)
    if found is None:
        return name.partition("::")[0]
    parts = found.group("where").split(".")
    while parts and (parts[-1] == found.group("name") or parts[-1][:1].isupper()):
        parts.pop()
    return "/".join(parts) + ".py"
