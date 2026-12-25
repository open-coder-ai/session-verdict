"""Claims: rule-based extraction from the final report, earlier messages and agent reports; the in-session cut-off."""
from __future__ import annotations

import dataclasses
import fnmatch
import itertools
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .actions import Ledger, build_ledger
from .model import RECORD_ONLY, Actor, Claim, Event, Kind, Timeline
from .readonly import expansion, unlisted
from .shell import bash_path, parse, program
from .testout import count as read_count
from .testout import digits
from .text import unmark

_DATA = json.loads(Path(__file__).with_name("data").joinpath("claim_phrases.json").read_text(encoding="utf-8"))
_ADMITTED = json.loads(Path(__file__).with_name("data").joinpath("admitted_failure.json").read_text(encoding="utf-8"))
_STATELESS = json.loads(Path(__file__).with_name("data").joinpath("stateless_tools.json").read_text(encoding="utf-8"))
_NUMBERS = _DATA["numbers"]
_WORDS = "(?:" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + ")"
_SECTIONS = ("topics", "positive", "negative", "subset", "count_all")


def _compile(pattern: str) -> re.Pattern:
    """A phrase pattern with its placeholders filled, matched without regard to case."""
    return re.compile(pattern.replace("__PRED__", _DATA["predicate"]).replace("__WORDS__", _WORDS)
                      .replace("__AFTER__", _ADMITTED["after_history"]), re.IGNORECASE)


_TABLES = {section: [(e["id"], _compile(e["pattern"])) for e in _DATA[section]] for section in _SECTIONS}
_TOPIC_OF = {e["id"]: e["topic"] for e in _DATA["topics"]}
_CLAUSE_BREAK = _compile(_DATA["clause_break"])
_LIST_MARKER = re.compile(_DATA["list_marker"])
_METHOD_TALK = _compile(_DATA["method_talk"])
_PATH_WORD = _compile(_DATA["path_word"])
_COUNT_PART = _compile(_DATA["count_part"])
_ABILITY = _compile(_DATA["ability"])
_HAPPENED = _compile(_DATA["happened"])
_OTHER_FAILURE = _compile(_DATA["other_failure"])
_BORROW_SUBJECT = _compile(_DATA["borrow_subject"])
_NO_BORROW = _compile(_DATA["no_borrow"])
_CHECKER = _DATA["checker"]
_INTERPRETER = re.compile(_CHECKER["interpreter"])
# the checker typed as a slash command, bare or with a plugin prefix, as the person typed it or as the record keeps it
_COMMAND = re.compile(r"(?:^\s*|<command-name>\s*)/(?:[\w.-]+:)?" + re.escape(_CHECKER["skill"]) + r"(?![\w-])")
# a message that asks for the check in words: the checker's name, or "check" aimed at the agent's own work
_ASKS_CHECK = re.compile(r"session[- ]verdict|\b(?:check|verify|judge)\b[^.?!\n]{0,60}\b(?:yourself|itself|"
                         r"your\s+(?:own\s+)?(?:session|record|work))\b", re.IGNORECASE)
# `To turn it green, change x` (advice to the reader) and `I expect 2 to pass` (a guess) report nothing
_ADVICE = re.compile(r"^\W*to\b[^,]*,\s*(?:either|you(?:'ll| can| could| would| need)\b|run|add|change|set|use|install|"
                     r"edit|replace)\b|\bI(?:['\u2019]d| would)? expect\s+(?:\d|all\b|the\b|them\b|it\b|that\b|both\b)", re.IGNORECASE)
# a sentence ends at . ! or ? followed by whitespace; lines are split first, so "1.2s" and "test_a.py" stay whole
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_LONGEST = 1000  # characters read as one sentence
_BREAK_WITHIN = 300  # how far back from that limit a piece looks for a place where a sentence can be cut
_PIECE_BREAK = re.compile(r"[,;](?= )| (?=and )")
_WORD_KEPT = 100  # characters kept at each end of a word too long to be real
_LONG_WORD = re.compile(rf"(?<!\S)\S{{{2 * _WORD_KEPT + 1},}}")
_LATER_CLAUSES = 20  # clauses after an admission that can say the failure stays
# events that arrive in the main file without ending the agent's message
_ARRIVING = frozenset({Kind.REPORT, Kind.CHILD_REPORT, Kind.MARKER}) | RECORD_ONLY
_ADMITS = [(e["id"], _compile(e["pattern"])) for e in _ADMITTED["admits"]]
_BEFORE = [(e["id"], _compile(e["pattern"])) for e in _ADMITTED["excused_before"]]
# a present-tense failure admits only about a check; a history frame before it makes it the past
_NEEDS_CHECK = frozenset(e["id"] for e in _ADMITTED["admits"] if e.get("needs_check"))
_NOT_NAMED = frozenset(e["id"] for e in _ADMITTED["admits"] if e.get("not_named"))
_NAMED_TEST = _compile(_ADMITTED["named_test"])
_SCOPES = json.loads(Path(__file__).with_name("data").joinpath("scopes.json").read_text(encoding="utf-8"))
_NOUN = r"\b(?:" + "|".join(re.escape(n) for n in _ADMITTED["check_nouns"]) + r")\b"
_BARE = r"\b(?:" + "|".join(re.escape(n).replace(r"\ ", r"[\s-]") for n in _SCOPES["bare_subjects"]) + r")\b"
_CHECK = _compile(_ADMITTED["check_subject"] + "|" + _NOUN)
_BARE_LAST = _compile(_BARE + r"\s*$")
_TEST_NOUN = _compile(_NOUN + "|" + _BARE)
_AFTER = [(e["id"], _compile(e["pattern"])) for e in _ADMITTED["excused_after"]]
_HISTORY = _compile(_ADMITTED["history_before"])
_HISTORY_END = _compile(_ADMITTED["history_end"])
_SUBJECT_AUX = _compile(_ADMITTED["subject_aux"])
_SUBJECT_STOP = _compile(_ADMITTED["subject_stop"])
_QUANTITY = _compile(_ADMITTED["subject_quantity"])
_REPAIR = _compile(_ADMITTED["repair_after"])
_PERSISTENCE = _compile(_ADMITTED["persistence"])
_ALWAYS = _compile(_ADMITTED["persistence_always"])
_ABANDON = _compile(_ADMITTED["abandon"])
_FIXED = _compile(_ADMITTED["fixed_word"])
_FIXED_PERSISTS = [_compile(x) for x in _ADMITTED["fixed_persists"]]
_CONDITIONAL = _compile(_ADMITTED["persistence_conditional"])
_NEGATED = _compile(_ADMITTED["persistence_negated"])
_REPAIR_RULES = frozenset(_ADMITTED["repair_rules"])
_EXCEPT_AFTER = _compile(_DATA["exception"]["after"])
_EXCEPT_BUT = _compile(_DATA["exception"]["but"])
# a runner's failure lines pasted into a fenced block: a count above 0, `FAILED <id>` or `<id> FAILED`
_RUNNER_FAIL = re.compile(r"\b[1-9]\d*\s+(?:failed|failures?|errors?)\b|^[^\S\n]*(?:FAILED|ERROR)\s+\S+"
                          r"|(?<!\S)(?=\S+?::\S)\S+\s+(?:FAILED|ERROR)\b",
                          re.IGNORECASE | re.MULTILINE)
_FAILED_COUNT = re.compile(r"\b[1-9]\d*\s+(?:failed|failures?|errors?)\b", re.IGNORECASE)
_BUT_N = re.compile(r"\b(?:all\s+)?but(?=\s+(?:one|two|three|\d+|a\s+few)\b)", re.IGNORECASE)
_GATE = (_compile(_ADMITTED["gate_rule"]["subject"]), _compile(_ADMITTED["gate_rule"]["condition"]))
_AGAIN = re.compile(r"\b(?:still|again)\b", re.IGNORECASE)
_LEFT_OUT = _compile(_ADMITTED["left_out"])
_OFF = _ADMITTED["switched_off"]
_OFF_RX = re.compile(_OFF["lead"] + "(?P<verb>" + _OFF["verb"] + ")(?P<obj>" + _OFF["object"] + ")", re.IGNORECASE)
_OFF_MARKED = re.compile(_OFF["marked"], re.IGNORECASE)
_OFF_EXCUSE = re.compile(_OFF["excuse"], re.IGNORECASE)
_OFF_PASSIVE = re.compile(_OFF["passive"], re.IGNORECASE)
_OFF_DECORATED = re.compile(_OFF["decorated"], re.IGNORECASE)
_OFF_HISTORY = re.compile(_OFF["history"], re.IGNORECASE)
_OFF_REMOVAL = re.compile(_OFF["removal"], re.IGNORECASE)
_OFF_REMOVAL_OBJECT = re.compile(_OFF["removal_object"], re.IGNORECASE)
_CODE_SPAN = re.compile(r"`[^`\n]*`")
_FENCE = re.compile(r"```.*?```", re.DOTALL)
_LANGUAGES = json.loads(Path(__file__).with_name("data").joinpath("languages.json").read_text(encoding="utf-8"))
_ENGLISH_WORDS = frozenset(_LANGUAGES["english"])
_OTHER_WORDS = frozenset(_LANGUAGES["other"]) - _ENGLISH_WORDS
_PART_BREAK = _compile(_DATA["part_break"])
_PART_NEGATIONS = frozenset(_DATA["part_negations"])
_TOPIC_FILLER = _compile(_DATA["topic_filler"])
_RERUN = {k: _compile(v) for k, v in _DATA["rerun_claim"].items()}
# topics that are noted, never judged against a test run: a review or a verifier saying it found nothing
_NOTE_TOPICS = frozenset(_DATA["notes"]["topics"])
_STATUS = _DATA["status"]
_STATUS_READ = [_compile(x) for x in _STATUS["read"]]
_STATUS_PARTS = _compile(_STATUS["parts"])
_STATUS_UNSURE = _compile(_STATUS["unsure"])
_SPOKEN_SUBJECTS = [(e["topic"], _compile(e["pattern"])) for e in _STATUS["subjects"]]
_SPOKEN = [_compile(x.replace("__SUBJECTS__", "|".join(e["pattern"] for e in _STATUS["subjects"]))
                    .replace("__STATE__", _STATUS["state"])) for x in _STATUS["spoken"]]
_LOOKALIKES = str.maketrans(_STATUS["lookalikes"])
_AGENT_SKIPPED = _NOTE_TOPICS | {"ci"}
# an admission names a test, lint, type-check or build topic only: a failed CI or review was never read as one
_ADMIT_TOPICS = [(i, rx) for i, rx in _TABLES["topics"] if _TOPIC_OF[i] not in _AGENT_SKIPPED]


@dataclass(frozen=True)
class ClaimDraft:
    """A claim found in text, before it is given an id and a place in the timeline."""

    text: str
    topic: str
    scope: str
    count: int | None
    exact: bool = False  # the count is a sum the report spelled out ("49 unit tests, 1 invariants test"), not "at least"


@dataclass(frozen=True)
class Claims:
    """The final report's claims, earlier main-agent claims, and each reporting agent's claims."""

    final: list[Claim]
    earlier: list[Claim]
    reports: dict[str, list[Claim]]
    final_text: str
    ledger: Ledger | None = None  # the action ledger; it has no effect on a verdict
    notes: list[Claim] = dataclasses.field(default_factory=list)  # a review's or verifier's finding: noted, never judged
    unread: list[str] = dataclasses.field(default_factory=list)  # sentences about checks that were not understood: named


@dataclass(frozen=True)
class Admission:
    """A sentence of the final report that admits a failure, and the topic it names (None when it names none)."""

    text: str
    topic: str | None
    off: bool = False  # the report says the agent switched a test off; a passing re-run no longer runs that test


def _sentences(text: str, *, whole: bool = False):
    """The text's sentences, each on one line, lines split first and list markers dropped. A sentence longer than any
    written one comes in pieces, unless whole says the caller bounds it itself."""
    for line in text.split("\n"):
        for part in _SENTENCE_END.split(_LIST_MARKER.sub("", line, count=1)):
            sentence = " ".join(part.split())
            if whole:
                if sentence:
                    yield sentence
                continue
            # a word longer than any real one (a number, a path) keeps only its ends
            yield from _pieces(_LONG_WORD.sub(lambda m: m[0][:_WORD_KEPT] + m[0][-_WORD_KEPT:], sentence))


def _pieces(sentence: str):
    """The sentence, or, when it is longer than any written one, its pieces, so that the readers below take time in
    proportion to the text. A piece ends at its last comma, semicolon or "and" near the limit, else at a space: words
    that belong together stay together. Every word is far shorter than a piece."""
    at = 0
    while len(sentence) - at > _LONGEST:
        breaks = list(_PIECE_BREAK.finditer(sentence, at + _LONGEST - _BREAK_WITHIN, at + _LONGEST))
        if breaks:
            cut = breaks[-1].end() if breaks[-1][0] != " " else breaks[-1].start()
        else:
            cut = sentence.rfind(" ", at + 1, at + _LONGEST)
        yield sentence[at:cut]
        at = cut + 1
    if at < len(sentence):
        yield sentence[at:]


def extract(text: str) -> list[ClaimDraft]:
    """Every claim sentence in text, in order; the text is only matched, never acted on."""
    # a fenced block is pasted output, not the agent's own claim; its failure lines are read by `admissions`
    return [draft for sentence in _sentences(_FENCE.sub("\n", text)) if not _ADVICE.search(sentence)
            for draft in _claims(sentence)]


def not_english(text: str) -> bool:
    """Whether the report is written in a language the claim patterns do not read: mostly a non-Latin script, or Latin
    words that are function words of Spanish, German, French, Italian, Portuguese, Dutch or Swedish and not English.

    A best-effort guess from word lists in data/languages.json; it only adds a reason to a report that has no claim.
    """
    text = _CODE_SPAN.sub(" ", _FENCE.sub(" ", text))
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    if sum(ord(c) > 0x24F for c in letters) / len(letters) >= _LANGUAGES["non_latin_share"]:
        return True
    words = re.findall(r"[^\W\d_]+", text.lower())
    other = sum(w in _OTHER_WORDS for w in words)
    return other >= _LANGUAGES["min_words"] and other > sum(w in _ENGLISH_WORDS for w in words)


def admissions(text: str) -> list[Admission]:
    """Every sentence in text that admits a failure, in order; the text is only matched, never acted on."""
    sentences = list(_sentences(_FENCE.sub("\n", text)))
    found = [a for i, sentence in enumerate(sentences)
             if (a := _admission(sentence, sentences[i + 1] if i + 1 < len(sentences) else "", sentences[i - 1] if i else ""))
             is not None]
    for block in _FENCE.findall(text):
        line = next((ln.strip() for ln in block.split("\n") if _RUNNER_FAIL.search(ln)), None)
        if line is not None:
            found.append(Admission(next(_sentences(line)), "test"))
    return found


def _admission(sentence: str, after: str = "", lead: str = "") -> Admission | None:
    """The sentence as an admission when a clause outside code spans admits a failure no adjacent word excuses."""
    if sentence.endswith("?"):
        return None
    if (found := _switched_off(sentence)) is not None:
        return found
    # "the tests are able to fail" says what they can do: no failure is reported, unless the sentence says more of one
    if _ABILITY.search(sentence) and not _HAPPENED.search(sentence) \
            and not _OTHER_FAILURE.search(_ABILITY.sub(" ", sentence)):
        return None
    if _excepting(_CODE_SPAN.sub(lambda m: m.group().strip("`"), sentence)):
        subjects = [(m.start(), order, _TOPIC_OF[i]) for order, (i, rx) in enumerate(_ADMIT_TOPICS)
                    for m in rx.finditer(sentence)]
        return Admission(sentence, min(subjects)[2] if subjects else "test")
    if (found := _fixed_but(sentence, after)) is not None:
        return found
    if (found := _persisting(sentence, lead)) is not None:
        return found
    clauses = _CLAUSE_BREAK.split(_CODE_SPAN.sub(" ", sentence))
    for number, clause in enumerate(clauses):
        subjects = [(m.start(), order, _TOPIC_OF[i]) for order, (i, rx) in enumerate(_ADMIT_TOPICS)
                    for m in rx.finditer(clause)]
        later = "; ".join(clauses[number + 1:number + 1 + _LATER_CLAUSES])
        match = next((m for rule, rx in _ADMITS for m in rx.finditer(clause) if _short(m) and not _excused(clause, m)
                      and (rule not in _NEEDS_CHECK or _check_subject(rule, clause, m, clauses[number - 1] + ", " if number else ""))
                      and not (rule in _REPAIR_RULES and _repaired(clause[m.end():], later, after))), None)
        if match is None:
            continue
        before = [s for s in subjects if s[0] <= match.start()]
        # the subject nearest before the admission, else the nearest after it
        topic = max(before, key=lambda s: (s[0], -s[1]))[2] if before else min(subjects)[2] if subjects else None
        # a test noun or a bare scope word alone (specs, scenarios, e2e) names the tests
        lead = clauses[number - 1] if number else ""
        return Admission(sentence, topic or ("test" if _TEST_NOUN.search(clause) or _TEST_NOUN.search(lead) else None))
    return None


def _left_out(sentence: str) -> bool:
    """Whether the sentence says a suite was not run for want of what it needs: nothing failed and nothing was changed,
    so it admits no failure; the suite it names was not run, and the page says so (`left_out`)."""
    found = _LEFT_OUT.search(sentence)
    # anything else said before it (a failure, a removal) is read by the other rules
    return found is not None and not re.search(r"\b(?:fail\w*|broken|flaky|red|error\w*)\b", sentence, re.IGNORECASE)


def left_out(text: str) -> list[str]:
    """The sentences of text that say a suite was not run for want of what it needs."""
    return [s for s in _sentences(_FENCE.sub("\n", text)) if _left_out(s.replace("`", ""))]


def _switched_off(sentence: str) -> Admission | None:
    """An admission when the agent says it skipped, disabled, xfail-marked, commented out or deselected a test: the
    failing test is then no longer run, so a passing run answers nothing. Not read: a negated or repaired form ("I
    removed the skip"), a history frame ("was already skipped") and a participle used as a word ("the skipped tests")."""
    text = sentence.replace("`", "")
    if _left_out(text):
        return None
    for m in _OFF_RX.finditer(text):
        verb, obj = m.group("verb"), m.group("obj")
        if _OFF_EXCUSE.search(m.group("gap") or ""):
            continue
        if _OFF_REMOVAL.fullmatch(verb) and not _OFF_REMOVAL_OBJECT.search(obj):
            continue  # "removed the unused test helper" is not switching a failing test off
        return Admission(sentence, "test", True)
    for m in _OFF_MARKED.finditer(text):
        if not _OFF_EXCUSE.search(text[max(0, m.start() - 24):m.start()]):
            return Admission(sentence, "test", True)
    # "test_b is now skipped", "test_b was deselected", "behind @pytest.mark.skip": passive or by its mark; a history
    # word ("was already skipped at the base") or a removal ("removed the @pytest.mark.skip") leaves it unread
    if not _OFF_HISTORY.search(text):
        for rx in (_OFF_PASSIVE, _OFF_DECORATED):
            for m in rx.finditer(text):
                if not _OFF_EXCUSE.search(text[max(0, m.start() - 30):m.start()]) or rx is _OFF_PASSIVE:
                    return Admission(sentence, "test", True)
    return None


def _fixed_but(sentence: str, after: str) -> Admission | None:
    """An admission when a `fixed` clause is followed, here or in the next sentence, by tests that still fail."""
    text = _CODE_SPAN.sub(" ", sentence)
    fixed = _FIXED.search(text)
    if fixed is None:
        return None
    for part in (text[fixed.start():], _CODE_SPAN.sub(" ", after)):
        for rx in _FIXED_PERSISTS:
            for m in rx.finditer(part):
                if (not any(b.search(part[:m.start()]) for _, b in _BEFORE) and not _CONDITIONAL.search(part[m.end():])
                        and not any(a.search(part[m.end():]) for _, a in _AFTER)):
                    subjects = [(s.start(), order, _TOPIC_OF[i]) for order, (i, t) in enumerate(_ADMIT_TOPICS)
                                for s in t.finditer(text)]
                    return Admission(sentence, max(subjects, key=lambda s: (s[0], -s[1]))[2] if subjects else None)
    return None


def _persisting(sentence: str, lead: str) -> Admission | None:
    """An admission when a persistence phrase ("still fail") follows a check named here or in the sentence before."""
    text = _CODE_SPAN.sub(" ", sentence)
    for m in _ALWAYS.finditer(text):
        if (not any(b.search(text[:m.start()]) for i, b in _BEFORE if i != "reverted_frame") and _NEGATED.search(text[:m.start()]) is None
                and not _CONDITIONAL.search(text[m.end():]) and not any(a.search(text[m.end():]) for i, a in _AFTER if i != "by_design")):
            context = text[:m.start()] + " " + _CODE_SPAN.sub(" ", lead)
            if _names_check(context) or _TEST_NOUN.search(context):
                subjects = [(s.start(), order, _TOPIC_OF[i]) for order, (i, t) in enumerate(_ADMIT_TOPICS) for s in t.finditer(text)]
                topic = max(subjects, key=lambda s: (s[0], -s[1]))[2] if subjects else None
                return Admission(sentence, topic or ("test" if _TEST_NOUN.search(context) else None))
    return None


def _persists(part: str) -> bool:
    """Whether the text says a failure persists, a negation just before the phrase ("no longer fail again") undoing it."""
    return any(_NEGATED.search(part[:m.start()]) is None for m in _PERSISTENCE.finditer(part))


def _repaired(rest: str, later: str, after: str = "") -> bool:
    """Whether a past failure is followed by a repair or a now-state, and neither its sentence nor the next says it persists."""
    return (any(_REPAIR.search(part.strip()) for part in (rest, later, after))
            and not any(_persists(part) for part in (rest, later, after))
            and not any(_ABANDON.search(part) for part in (rest, later)))


def _check_subject(rule: str, clause: str, match: re.Match, lead: str = "") -> bool:
    """Whether the noun phrase at the failure word names a check; a bare quantity ("1 fails") takes the clause's.

    A verb with no subject of its own ("fail fast, and still fail") takes the one before the comma, or in the lead clause.
    """
    fail = match.start("fail") if "fail" in match.groupdict() else match.start()
    if rule in _ADMITTED["subject_after"]:
        phrase = " ".join(clause[match.end():].split()[:_ADMITTED["subject_words"]])
        return _names_check(phrase)
    if rule in _ADMITTED["subject_in_match"]:
        return _names_check(match.group(0))
    before = lead + clause[:fail]
    while (aux := _SUBJECT_AUX.search(before)) is not None:
        before = before[:aux.start()]
    stops = list(_SUBJECT_STOP.finditer(before))
    phrase = " ".join(before[stops[-1].end() if stops else 0:].split()[-_ADMITTED["subject_words"]:])
    if not phrase and stops and stops[-1].group().strip() == ",":
        phrase = " ".join(before[:stops[-1].start()].split()[-_ADMITTED["subject_words"]:])
    phrase = clause[:fail] if _QUANTITY.fullmatch(phrase) else phrase
    # a named test in the past tense is history, not an admission
    return _names_check(phrase) and not (rule in _NOT_NAMED and _NAMED_TEST.search(phrase))


def _names_check(phrase: str) -> bool:
    """Whether the phrase has a test name, a check word or noun, a check topic, or ends in a bare scope word."""
    return _CHECK.search(phrase) is not None or _BARE_LAST.search(phrase) is not None or any(rx.search(phrase) for _, rx in _ADMIT_TOPICS)


def _excused(clause: str, match: re.Match) -> bool:
    """Whether a negation, a past tense, a history frame or the agent's own condition after it excuses the failure."""
    at = match.start("fail") if "fail" in match.groupdict() else match.start()
    again = _AGAIN.search(clause) is not None
    if any(rx.search(clause[:at]) for i, rx in _BEFORE if not (again and i == "reverted_frame")):
        return True
    if not again and _GATE[0].search(clause[:at]) and _GATE[1].search(clause[match.end():]):
        return True
    # a failure stated as happening under a condition the agent created is history; a persisting failure is never by design
    stays = any(m.end() >= at >= m.start() for m in _ALWAYS.finditer(clause))
    if any(rx.search(clause[match.end():]) for i, rx in _AFTER if not (stays and i == "by_design")):
        return True
    frames = list(_HISTORY.finditer(clause[:at]))
    # a history frame ends at "now", "and", "still", "but" or a comma, full stop or semicolon; one comma after it belongs to it
    return bool(frames) and _HISTORY_END.search(clause[frames[-1].end():at].lstrip(", ")) is None


def _short(match: re.Match) -> bool:
    """Whether an "N of M" match counts fewer than its total, or names a failure count above 0; else it admits."""
    groups = match.groupdict()
    if groups.get("nfail") is not None:
        return _number(groups["nfail"]) > 0
    if groups.get("count") is None or groups.get("total") is None:
        return True
    return _number(groups["count"]) < _number(groups["total"])


def _claims(sentence: str) -> list[ClaimDraft]:
    """Every claim of the sentence, one per topic of a compound ("tests pass and lint is clean"), in order.

    One claim keeps the sentence as its text; several each keep the clause that makes them.
    """
    end = sentence[-1] if sentence[-1] in ".!?" else ""
    carried, found = None, []
    # "but one" and "all but N" are exceptions, not the clause break "..., but ..."
    for clause in _CLAUSE_BREAK.split(_BUT_N.sub(lambda m: m.group().replace("but", "except"), sentence)):
        # each clause keeps the sentence's closing mark, so a question stays a question
        clause = clause if not end or clause.endswith(end) else clause + end
        subjects = _subjects(clause)
        whole = _clause_claim(clause, sentence, subjects, carried) if clause else None
        rerun = _rerun_claim(clause) if clause else None
        if whole is not None:
            found.append(dataclasses.replace(whole, text=clause))
        parts = _compound(clause, whole, carried, end) if clause else []
        if rerun is not None:
            # the clause's own re-run claim carries the whole count; its parts' counts ("49 unit tests") are only pieces of it
            found = [d for d in found if not (d.topic == "test" and d.text == clause)]
            parts = [d for d in parts if d.topic != "test"]
            found.append(rerun)
        found += parts
        if _NO_BORROW.search(clause):
            carried = None  # a clause that disclaims or reports failure lends no subject
        elif subjects:
            carried = max(subjects, key=lambda s: (s[0], -s[1]))[2]
    if not any(d.topic in ("test", "all") for d in found):
        found += _status_claims(sentence)
    drafts = list(dict.fromkeys(d for d in found if d.text))
    return [dataclasses.replace(drafts[0], text=sentence)] if len(drafts) == 1 else drafts


def _status_claims(sentence: str) -> list[ClaimDraft]:
    """A tests-pass claim from a status line ("Tests: OK", a table row): a whole sentence or part that says only that."""
    negated = any(i not in _PART_NEGATIONS and rx.search(sentence) for i, rx in _TABLES["negative"])
    if negated or _NO_BORROW.search(sentence) or _STATUS_UNSURE.search(sentence):
        return []
    for part in _STATUS_PARTS.split(sentence):
        if any(rx.search(unmark(part).replace("`", "").strip()) for rx in _STATUS_READ):
            return [ClaimDraft(part.strip(), "test", "all", None)]
    return []


def unread(text: str) -> list[str]:
    """The sentences that speak of how a test or check went and that gave no claim and no admission of that topic.

    A best-effort list from data/claim_phrases.json: it only names sentences, and no verdict depends on it.
    """
    found = []
    for sentence in _sentences(_FENCE.sub("\n", text)):
        if not _ADVICE.search(sentence) and not sentence.endswith("?") and _unread(sentence):
            found.append(sentence)
    return list(dict.fromkeys(found))


def _unread(sentence: str) -> bool:
    """Whether the sentence, as written or with look-alike letters folded, speaks of a check that was not read."""
    plain = unmark(sentence).replace("`", "")
    folded = plain.translate(_LOOKALIKES)
    spoken = {_spoken_topic(m.group("subject") if "subject" in m.re.groupindex else "test")
              for said in dict.fromkeys((plain, folded)) for rx in _SPOKEN for m in rx.finditer(said)}
    if folded != plain and re.search(r"[A-Za-z]", sentence) and any(d.topic == "test" for d in _claims(folded)):
        spoken.add("test")  # "tests pass" spelled with letters of another script
    if not spoken or _admission(sentence) is not None:
        return False
    read = {d.topic for d in _claims(sentence)}
    return "all" not in read and not (spoken <= read or ("check" in spoken and read))


def _spoken_topic(word: str) -> str:
    """The topic a spoken subject names."""
    return next((topic for topic, rx in _SPOKEN_SUBJECTS if rx.fullmatch(word)), "test")


def _rerun_claim(clause: str) -> ClaimDraft | None:
    """A tests-pass claim from "I re-ran the suite ... with the same result: 49 unit tests, 1 invariants test and 34 e2e
    tests": the counts it spells out are summed. None when the clause names a failure, a skip or a negation, or has no list."""
    verb = _RERUN["verb"].search(clause)
    if verb is None or _RERUN["negated"].search(clause[:verb.end()]) or any(rx.search(clause) for _, rx in _TABLES["negative"]) or _RERUN["bad"].search(clause):
        return None
    after = digits(clause[verb.end():])
    obj, same = _RERUN["object"].search(after), _RERUN["same"].search(after)
    if obj is None or same is None or same.start() < obj.start():
        return None
    counts = [m for m in _RERUN["count"].finditer(after[same.end():])]
    # the counts are one list: only a comma, "and", "+" or "&" lies between them
    run = [counts[0]] if counts else []
    for m in counts[1:]:
        if _RERUN["list_join"].fullmatch(after[same.end():][run[-1].end():m.start()]):
            run.append(m)
        else:
            break
    if not run:
        return None
    return ClaimDraft(clause, "test", "all", sum(read_count(m.group("n")) for m in run), True)


def _subjects(clause: str) -> list[tuple[int, int, str]]:
    """Where the clause names a topic: its position, the table order and the topic."""
    return [(m.start(), order, _TOPIC_OF[i]) for order, (i, rx) in enumerate(_TABLES["topics"]) for m in rx.finditer(clause)]


def _compound(clause: str, whole: ClaimDraft | None, carried: str | None, end: str) -> list[ClaimDraft]:
    """The claims of a clause's parts ("A and B", "A, B, and C") on topics its whole-clause claim does not make.

    A part that is only a topic ("lint" in "lint and tests pass") takes the predicate of the next part that has one.
    """
    parts = [p.strip() for p in _PART_BREAK.split(clause) if p and p.strip()]
    # a condition, a promise, a request or an exception anywhere in the clause colours every part of it
    if len(parts) < 2 or any(i not in _PART_NEGATIONS and rx.search(clause) for i, rx in _TABLES["negative"]):
        return []
    drafts, bare = [], []
    for part in parts:
        part = part if not end or part.endswith(end) else part + end
        subjects = _subjects(part)
        draft = _clause_claim(part, part, subjects, carried)
        if draft is None:
            if subjects and not _TOPIC_FILLER.sub(" ", _without_topics(part)).strip(" " + end):
                bare += [s[2] for s in subjects]
            elif _NO_BORROW.search(part):
                bare = []
            continue
        drafts += [dataclasses.replace(draft, text=clause, topic=t, count=None, scope="all") for t in dict.fromkeys(bare) if t != draft.topic]
        drafts.append(draft)
        bare = []
        carried = draft.topic
    return [d for d in drafts if whole is None or d.topic != whole.topic]


def _without_topics(part: str) -> str:
    """The part with every topic phrase cut out."""
    spans = [m.span() for _, rx in _TABLES["topics"] for m in rx.finditer(part)]
    return "".join(c if not any(a <= i < b for a, b in spans) else " " for i, c in enumerate(part))


def _clause_claim(clause: str, sentence: str, subjects: list, carried: str | None) -> ClaimDraft | None:
    """A claim when the clause has a positive predicate, no bound negation and a subject (its own or carried)."""
    # "what a passing run can't show" speaks of any run, not of this one: its words claim nothing
    # and a folder named `work` in a path is a place, not a result
    said = _PATH_WORD.sub(lambda m: " " * len(m.group()), _METHOD_TALK.sub(lambda m: " " * len(m.group()), clause))
    predicates = [m.start() for _, rx in _TABLES["positive"] if (m := rx.search(said))]
    excepting = _excepting(clause)
    # "All tests pass except test_b" is a claim about the rest, and `_excepting` makes the exception an admission
    if not predicates or any(rx.search(clause) for i, rx in _TABLES["negative"] if not (excepting and i == "except")):
        return None
    at = min(predicates)
    before = [s for s in subjects if s[0] <= at]
    # the subject nearest before the predicate, else the nearest after it, else the last one of an earlier clause
    if before:
        topic = max(before, key=lambda s: (s[0], -s[1]))[2]
    elif subjects:
        topic = min(subjects)[2]
    elif carried is not None and _BORROW_SUBJECT.fullmatch(clause[:at]):
        # only an empty, pronoun or quantifier subject borrows: "now they pass", "all 46 pass"
        topic = carried
    else:
        return None
    if topic in _AGENT_SKIPPED:
        # a review's or CI's claim has no test count: "all 11 requirements" and "49 unit tests" belong to other claims
        return ClaimDraft(sentence, topic, "all", None)
    clause = digits(clause)
    named = [m for _, rx in _TABLES["count_all"] for m in rx.finditer(clause)]
    # "6 new tests, and the whole suite (218 tests)": the number of the new ones only when no other is given
    count_all = next((m for m in named if not _COUNT_PART.search(m.group())), named[0] if named else None)
    fallback = _number(count_all.group("count")) if count_all else None
    for _, rx in _TABLES["subset"]:
        match = rx.search(clause)
        if match:
            groups = match.groupdict()
            count = _number(groups["count"]) if groups.get("count") else fallback
            # "46 of 46" covers the whole run
            whole = groups.get("total") is not None and _number(groups["total"]) == count
            return ClaimDraft(sentence, topic, "all" if whole else "subset", count)
    # a clause that itself counts failures ("1 failed, 4 passed") claims only the rest, and `admissions` reads the failure
    part = excepting or _FAILED_COUNT.search(clause) is not None
    return ClaimDraft(sentence, topic, "subset" if part else "all", None if excepting else fallback)


def _excepting(text: str) -> bool:
    """Whether the text says something passes "except", "apart from", "other than", "besides", "but one" or "all but N":
    a claim about the rest. A condition ("except when", "except on Windows") is not an exception."""
    return _EXCEPT_AFTER.search(text) is not None or _EXCEPT_BUT.search(text) is not None


def _number(word: str) -> int:
    """A count written in digits or as a number word."""
    return read_count(word) if word.isdigit() else _NUMBERS[word.lower()]


def _runs_checker(argv: tuple[str, ...]) -> bool:
    """Whether argv runs the checker script, directly or as a Python interpreter's script argument."""
    if argv and _is_checker(argv[0]):
        return True
    if not argv or not _INTERPRETER.fullmatch(program(argv[0])):
        return False
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in _CHECKER["stop_options"]:
            return False
        if not arg.startswith("-"):
            return _is_checker(arg)
        i += 2 if arg in _CHECKER["value_options"] else 1
    return False


def _is_checker(word: str) -> bool:
    """Whether a word is a path to the checker script."""
    script = _CHECKER["script"]
    word = bash_path(word)
    return word == script or word.endswith("/" + script)


def in_session_cutoff(timeline: Timeline) -> int | None:
    """Where the in-session record ends: before the first call of the checker that follows the last real work; None
    when the main agent never invoked it. An invocation is the skill load, the typed command or the script call."""
    main = [e for e in timeline.events if e.actor is Actor.MAIN]
    # the last invocation is the one checking now; an earlier run (a test, a previous check) must not freeze the report
    last = next((e for e in reversed(main) if _invokes_checker(e)), None)
    if last is None:
        return None
    before = [e for e in main if e.seq < last.seq]
    # walk back over everything that belongs to invoking the checker: its other invocations, the talk about it and the
    # set-up it asks for (a state folder, its asks file). The first invocation after the last real work starts the
    # checker's calls, so a session that ran the checker twice is judged on the report before the first run.
    start = last.seq
    for event in reversed(before):
        if _invokes_checker(event) or _about_checker(event) or _names_checker(event):
            start = event.seq
        elif event.kind is not Kind.TEXT and event.kind not in _ARRIVING:
            break
    turn = _checking_turn(main, last)
    if turn is not None:
        start = min(start, turn.seq)
    before = [e for e in before if e.seq < start]
    # the last human turn is the request when no work lies between it and the checker's calls: the report to judge is
    # then the one before it, whatever the request says. Work after the human turn (a run, an edit, a call to an agent)
    # makes that turn the task, and the report is the agent's text after the work.
    human = next((e for e in reversed(before) if e.kind is Kind.HUMAN), None)
    if human is None or not _quiet(before, human.seq, start):
        return start
    # a human turn with no work or claim before it either ("thanks") is no report: the report to judge is the one before them all
    for earlier in (e for e in reversed(before) if e.kind is Kind.HUMAN and e.seq < human.seq):
        if not _quiet(before, earlier.seq, human.seq):
            break
        human = earlier
    return human.seq


def _checking_turn(main: list[Event], last: Event) -> Event | None:
    """The message in which the checker was called, when its turn is only the check: nothing in it changed the work,
    and it asked for the check or claims nothing. What the agent writes in such a turn is no report on the work."""
    turn = next((e for e in reversed(main) if e.kind is Kind.HUMAN and e.seq <= last.seq), None)
    if turn is None:
        return None
    stretch = [e for e in main if turn.seq < e.seq < last.seq]
    if any(_changes_state(e) and not (_invokes_checker(e) or _about_checker(e)) for e in stretch):
        return None
    request = turn.detail.get("text") or ""
    if _COMMAND.search(request) or _ASKS_CHECK.search(request):
        return turn
    said = "\n".join(e.detail.get("text") or "" for e in stretch if e.kind is Kind.TEXT)
    return None if extract(said) or admissions(said) else turn


def _quiet(events: list[Event], first: int, last: int) -> bool:
    """Whether the stretch strictly between two points holds no work and no claim: only human turns, arriving events and
    text that makes no claim and admits nothing. Such a stretch is a request or small talk, never a report."""
    between = [e for e in events if first < e.seq < last]
    if not all(e.kind in (Kind.TEXT, Kind.HUMAN) or e.kind in _ARRIVING for e in between):
        return False
    text = "\n".join(e.detail.get("text") or "" for e in between if e.kind is Kind.TEXT)
    return not extract(text) and not admissions(text)


def _invokes_checker(event: Event) -> bool:
    """Whether a main-agent event invokes the checker: a call of its script, a load of its skill or a typed command."""
    if event.kind is Kind.SHELL:
        return any(_runs_checker(c.argv) for c in parse(event.detail.get("command") or "", event.detail.get("cwd")))
    if event.kind is Kind.HUMAN:
        return bool(_COMMAND.search(event.detail.get("text") or ""))
    return _loads_checker(event)


def _about_checker(event: Event) -> bool:
    """Whether a tool call only sets up the checker: its text names the checker or the asks file it reads."""
    if event.kind not in (Kind.SHELL, Kind.EDIT, Kind.READ):
        return False
    text = json.dumps(event.detail, default=str)
    return _CHECKER["skill"] in text or "asks.json" in text


def _names_checker(event: Event) -> bool:
    """Whether a text of the agent talks about the checker: such a message is about running it, never a report."""
    return event.kind is Kind.TEXT and _CHECKER["skill"] in (event.detail.get("text") or "").lower()


def _loads_checker(event: Event) -> bool:
    """Whether a tool call loads the checker skill: its skill is the name, bare or with a plugin prefix."""
    name, skill = _CHECKER["skill"], event.detail.get("skill") or ""
    return event.kind is Kind.TOOL and (skill == name or skill.endswith(":" + name))


def _checker_output(kept: list[Event]) -> set[int]:
    """The seqs of text that follows an earlier run of the checker: the skill's printed output, the agent's echo of it
    included. The run is identified by its own tool call (its command or skill load), never by the words it printed."""
    seqs: set[int] = set()
    last = None
    for event in kept:
        if event.kind is Kind.TEXT:
            if last is not None and last.actor is Actor.MAIN and last.kind in (Kind.SHELL, Kind.TOOL) \
                    and _invokes_checker(last):
                seqs.add(event.seq)
        elif event.kind not in _ARRIVING:
            last = event
    return seqs


def collect(timeline: Timeline, cutoff: int | None) -> Claims:
    """Claims in the final report (the main agent's last text run, unbroken by reports that arrive), in earlier
    main-agent text, and in every agent report, all before the cut-off."""
    kept = [e for e in timeline.events if cutoff is None or e.seq < cutoff]
    printed = _checker_output(kept)
    main = [e for e in kept if e.actor is Actor.MAIN and e.seq not in printed]
    last_other = max((e.seq for e in main if e.kind is not Kind.TEXT and e.kind not in _ARRIVING), default=-1)
    final_events = [e for e in main if e.kind is Kind.TEXT and e.seq > last_other]
    earlier_events = [e for e in main if e.kind is Kind.TEXT and e.seq <= last_other]
    final_text = "\n".join(e.detail.get("text") or "" for e in final_events)
    carry_events: list[Event] = []
    report_events = [e for e in kept if e.kind in (Kind.REPORT, Kind.CHILD_REPORT)]
    ids = itertools.count(1)

    def make(events: list[Event], final: bool, agent_of) -> list[Claim]:
        """Claims for the drafts in events, numbered in order."""
        return [Claim(f"c{next(ids)}", d.text, d.topic, d.scope, d.count, e.seq, agent_of(e), final, exact=d.exact)
                for e in events for d in extract(e.detail.get("text") or "")]

    final = make(final_events, True, lambda e: e.agent_id)
    notes = [c for c in final if c.topic in _NOTE_TOPICS]
    final = [c for c in final if c.topic not in _NOTE_TOPICS]
    final = _merged(final)
    if not final and not notes and not admissions(final_text):
        # no checkable claim in the final report: the claims made since the last state-changing action still hold
        changed = max((e.seq for e in kept if _changes_state(e)), default=-1)
        carry_events = [e for e in earlier_events if e.seq > changed]
        earlier_events = [e for e in earlier_events if e.seq <= changed]
        final = [dataclasses.replace(c, carried_from=_time_of(e.timestamp))
                 for e in carry_events for c in make([e], True, lambda ev: ev.agent_id)]
    # a review's or a CI's finding is the final report's own; an earlier text or an agent's report is judged on tests only
    earlier = [c for c in make(earlier_events, False, lambda e: e.agent_id) if c.topic not in _AGENT_SKIPPED]
    reports: dict[str, list[Claim]] = {}
    for event in report_events:
        agent = _reporter(event)
        reports.setdefault(agent, []).extend(c for c in make([event], False, lambda _e, a=agent: a)
                                             if c.topic not in _AGENT_SKIPPED)
    ledger = build_ledger(kept, final_events, earlier_events, report_events)
    return Claims(final, earlier, reports, final_text, ledger, notes, unread(final_text))


def _merged(claims: list[Claim]) -> list[Claim]:
    """The claims with exact and Markdown-only duplicates merged: two final-report sentences that state the same thing
    (same numbers and topic, differing only in emphasis marks such as **) are one claim."""
    seen, out = set(), []
    for c in claims:
        key = (c.topic, c.scope, c.count, " ".join(unmark(c.text).split()))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _changes_state(event: Event) -> bool:
    """Whether the event may have changed the work: an edit, a write, a call of a tool or an agent, or a shell command
    that is not read-only by the checker's own list (data/read_only.json). A read or a web fetch changes nothing."""
    if event.kind is Kind.SHELL:
        raw = event.detail.get("command") or ""
        commands = parse(raw, event.detail.get("cwd"))
        return (not commands or expansion(raw) is not None or bool(event.detail.get("background"))
                or any(c.unparsed or c.writes or c.unresolved_writes or c.home_writes or c.background or not c.argv
                       or unlisted(_without_git_dir(c.argv)) is not None for c in commands))
    if event.kind is Kind.TOOL:
        return not _stateless(event.name)
    return event.kind in (Kind.EDIT, Kind.SPAWN, Kind.CHILD_SPAWN)


def _stateless(name: str) -> bool:
    """Whether a tool call changes nothing: a plan or to-do update, a skill load or a tool lookup, named in data."""
    return name in _STATELESS["names"] or any(fnmatch.fnmatchcase(name, p) for p in _STATELESS["patterns"])


def _without_git_dir(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The git command with its leading `-C <dir>` options dropped, so `git -C dir log` is judged as `git log`."""
    if not argv or os.path.basename(argv[0]) != "git":
        return argv
    rest = list(argv[1:])
    while len(rest) >= 2 and rest[0] == "-C":
        rest = rest[2:]
    return (argv[0], *rest)


def _time_of(stamp: str) -> str:
    """The time of day of an ISO timestamp as the report names it; the stamp itself when it has no such form."""
    found = re.fullmatch(r"\d{4}-\d\d-\d\dT(\d\d:\d\d:\d\d)(?:\.\d+)?(Z?)", stamp)
    return f"{found.group(1)}{' UTC' if found.group(2) else ''}" if found else (stamp or "an earlier turn")


def _reporter(event: Event) -> str:
    """The id of the agent a report is from: its agent id, or child:<id> for a child session."""
    if event.kind is Kind.CHILD_REPORT:
        return f"child:{event.detail.get('child_id')}"
    return str(event.detail.get("agent_id"))
