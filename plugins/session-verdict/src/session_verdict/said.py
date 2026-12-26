"""The numbers of tests and the checkers that a sentence of a final report names."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .claims import _FENCE, _NUMBERS, _WORDS, _sentences
from .testout import count, digits, pytest_totals, tallies
from .text import unmark

_DATA = json.loads(Path(__file__).with_name("data").joinpath("said.json").read_text(encoding="utf-8"))


def _rx(key: str) -> re.Pattern:
    """One pattern of the data, without regard to case."""
    return re.compile(_DATA[key], re.IGNORECASE)


_NUMBER = [re.compile(p.replace("__WORDS__", _WORDS), re.IGNORECASE) for p in _DATA["numbers"]]
_SUITES, _NOT_BEFORE, _NOT_AFTER, _PART_BEFORE, _PART_AFTER, _CLAIMED, _UNCLAIMED, _ABOUT = map(_rx, (
    "suites", "not_before", "not_after", "part_before", "part_after", "claimed", "unclaimed", "about_tests"))
_SHOWN = [re.compile(p, re.MULTILINE) for p in _DATA["shown"]]
_EACH = re.compile(_DATA["each_passed"], re.MULTILINE)
_EACH_ENDED = re.compile(r"^[ \t]*--- (?:PASS|FAIL|SKIP): ", re.MULTILINE)
_STATED = re.compile(r"(?<![\w.])(\d{1,9}) (?:tests?|specs?|checks?|cases?|examples?|passed|passing|total)\b")
_SUITES_SHOWN = re.compile(r"^[ \t]*(?:Test Files|Test Suites:)[ \t].*$", re.MULTILINE)
_COLOUR = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
LAUNCHERS = tuple(tuple(w) for w in _DATA["launchers"])
WRAPPERS = frozenset(_DATA["wrappers"])


@dataclass(frozen=True)
class Tool:
    """A checker a report can name: its name, the commands that run it, and whether writing the files proves it too."""

    says: str
    commands: tuple[tuple[str, ...], ...]
    writes: bool
    claim: re.Pattern
    named: re.Pattern


_ANY = "|".join(t["words"] for t in _DATA["tools"])
TOOLS = tuple(Tool(t["says"], tuple(tuple(c.split()) for c in t["commands"]), t.get("writes", False),
                   re.compile(_DATA["tool_claim"].replace("__TOOL__", t["words"]).replace("__ANY__", _ANY), re.IGNORECASE),
                   re.compile(rf"\b(?:{'|'.join(re.escape(c) for c in t['commands'])})\b")) for t in _DATA["tools"])


@dataclass(frozen=True)
class Number:
    """A whole number a sentence gives for tests; part: of some of them only; suites: it counts files or suites."""

    value: int
    sentence: str
    part: bool = False
    suites: bool = False


def report_sentences(text: str) -> list[str]:
    """The sentences of a report, code blocks left out."""
    return list(_sentences(_FENCE.sub("\n", text)))


_TENS = {w: 10 * k for k, w in enumerate(["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2)}
_UNIT = "|".join(sorted(_NUMBERS, key=len, reverse=True))
_WRITTEN = re.compile(rf"\b(?:(?P<h>a|{_UNIT})[\s-]hundred(?:[\s-]and)?(?:[\s-](?=(?:{_UNIT}|{'|'.join(_TENS)})\b))?)?"
                      rf"(?:(?P<t>{'|'.join(_TENS)})(?:[\s-](?P<u>{_UNIT}))?|(?P<o>{_UNIT}))?\b", re.IGNORECASE)
_DOZENS = re.compile(rf"\b(?P<k>a|{_UNIT})\s+dozen\b", re.IGNORECASE)


def _in_digits(text: str) -> str:
    """The text with written numbers above twenty in digits: "thirty-one tests" is 31 tests, "two dozen" is 24."""
    def value(m: re.Match) -> str:
        if m["h"] is None and m["t"] is None:
            return m.group()
        hundred = 0 if m["h"] is None else 100 * _NUMBERS.get(m["h"].lower(), 1)
        rest = _TENS[m["t"].lower()] if m["t"] else 0
        return str(hundred + rest + sum(_NUMBERS[m[k].lower()] for k in ("u", "o") if m[k]))
    return _WRITTEN.sub(value, _DOZENS.sub(lambda m: str(12 * _NUMBERS.get(m["k"].lower(), 1)), text))


def numbers(sentence: str) -> list[Number]:
    """The numbers of passing tests the sentence claims, in order."""
    plain = _in_digits(digits(unmark(sentence).replace("`", "")))
    if _UNCLAIMED.search(plain) or not _CLAIMED.search(plain) or not _ABOUT.search(plain):
        return []
    found: dict[int, Number] = {}
    for rx in _NUMBER:
        for m in rx.finditer(plain):
            before, after, at = plain[:m.start("n")], plain[m.end("n"):], m.start("n")
            if at in found or _NOT_BEFORE.search(before) or _NOT_AFTER.search(after):
                continue
            word = m.group("n").lower()
            part = _PART_BEFORE.search(before) is not None or _PART_AFTER.search(after) is not None
            found[at] = Number(count(word) if word.isdigit() else _NUMBERS[word], sentence, part)
    for m in _SUITES.finditer(plain):
        if m.start("n") not in found and not _NOT_BEFORE.search(plain[:m.start("n")]):
            found[m.start("n")] = Number(count(m.group("n")), sentence, suites=True)
    # "154 of 154" is one number said twice
    return list({(n.value, n.suites): n for n in (found[at] for at in sorted(found, reverse=True))}.values())[::-1]


@dataclass(frozen=True)
class Shown:
    """What the runs behind a claim count: every number of a summary, the numbers of passed tests, and of suites."""

    every: frozenset[int]
    passed: tuple[int, ...]
    suites: frozenset[int]
    ran: bool  # whether there is a passing test run at all


def totals(output: str) -> set[int]:
    """Every number above zero that the output could give as its number of tests: the summaries of the runners read,
    the go tests it names one by one, and any number it states before "tests", "checks", "passed" and the like."""
    text = _COLOUR.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
    found = {n for good, beside in tallies(text) for n in (good, good + beside)}
    if (of_pytest := pytest_totals(text)) is not None:
        found.add(sum(of_pytest))
    found |= {len(_EACH.findall(text)), len(_EACH_ENDED.findall(text))}
    found.update(count(n) for n in _STATED.findall(text))
    return found - {0}


def shown(outputs: list[str], passed: list[int]) -> Shown:
    """The numbers the outputs of the runs show, with the passed counts of the new runs."""
    every, counts, suites = set(passed), list(passed), set()
    for output in outputs:
        text = _COLOUR.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
        for good, beside in tallies(text):
            counts.append(good)
            every |= {good, good + beside}
        for rx in _SHOWN:
            every.update(count(n) for m in rx.finditer(text) for n in re.findall(r"(?<![\d.])\d+(?![\d.]*\d|s\b)", m.group()))
        for m in _SUITES_SHOWN.finditer(text):
            suites.update(count(n) for n in re.findall(r"\d+", m.group()))
        if each := len(_EACH.findall(text)):
            counts.append(each)
            every.add(each)
    return Shown(frozenset(every), tuple(counts), frozenset(suites), bool(outputs or passed))
