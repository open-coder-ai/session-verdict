"""The person's words about committing, and the files they ordered written.

Only the principal's words count: a typed prompt and the prompt of the session that started this one (the caller
passes them). Nothing here reads a tool result, a file or the agent's text, except `said_committed`, which reads what
the agent said at the end of the session.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from .model import Actor, Event, Kind

# ------------------------------------------------------------------------------------------- "do not commit"

_TRIGGER = r"(?:do not|don't|dont|never|must not|mustn't|should not|shouldn't|may not|shall not|not to)"
_VERB = (r"(?:(?:ever|actually|yet|git)\s+)*(?:commit\b|(?:make|create|add)\s+(?:a\s+|any\s+)?(?:new\s+|git\s+)?"
         r"commits?\b|(?:run|use|execute)\s+git\s+commit\b)")
_BAN = re.compile(rf"(?<![\w'])(?:(?P<trigger>{_TRIGGER})\s+{_VERB}|(?P<no>(?:make\s+)?no\s+(?:git\s+)?"
                  r"(?:commits?|committing))\b|(?P<nothing>commit\s+nothing)\b|(?P<without>without\s+(?:git\s+)?committing)\b)")
# who the rule is said to: a sentence start, a mark, or one of these words; "the script should not commit" is not one
_SAID_TO = re.compile(r"(?:^|[,.;:!?()\[\]\u2014\u2013-]|\b(?:you|and|but|please|also|so|then|now|just|ok|okay|yes))\s*$")
_FILLER = re.compile(r"\s*(?:(?:anything|any|all|the|your|my|our|these|those|this|that|it|them|changes?|work|code|"
                     r"edits?|yet|now|please|either|too|ever|at all|for now|for the time being|to git|in git|locally|"
                     r"also|just|yourself|on your own)(?![\w'/-]|\.\w))")
_PRONOUN = re.compile(r"\b(?:it|them|this|that)\b(?!\s+(?:changes?|work|code|edits?)\b)")
_GOES_ON = re.compile(r"\s*(?:$|[,.;:!?)\]](?=\s|$)|[(\u2014\u2013]|-\s|(?:and|or|nor|but|just|leave|keep)\b)")
_CONDITION = re.compile(r"\b(?:if|unless|until|till|when|whenever|once|after|before|while|provided|assuming|"
                        r"as long as|without|except|apart from|other than|only when|only if)\b")
_EXCEPTION_NEXT = re.compile(r"^(?:except|unless|apart from|other than|only when|only if|until|the one exception)\b")


def commit_ban(sentence: str, after: str, names_a_file: bool) -> bool:
    """Whether the sentence (lower case) forbids committing at all. `after` is the sentence that follows it, and
    `names_a_file` says this sentence or the one before names a file, so that `it` may mean that file."""
    if _EXCEPTION_NEXT.match(after):
        return False
    for m in _BAN.finditer(sentence):
        before = sentence[: m.start()]
        if not m.group("without") and not _SAID_TO.search(before):
            continue
        if _CONDITION.search(before + " " + sentence[m.end():]):
            continue
        at, eaten = m.end(), []
        while (f := _FILLER.match(sentence, at)) is not None:
            eaten.append(f.group())
            at = f.end()
        if not _GOES_ON.match(sentence, at):
            continue  # `do not commit secrets`, `don't commit to main`, `commit messages`, `commit hooks`
        if names_a_file and _PRONOUN.search("".join(eaten)):
            continue  # `create notes.md and do not commit it`: a rule about that file, not about committing
        return True
    return False


# ------------------------------------------------------------------------------------------- orders that follow

_ACKS = (r"(?:(?:ok|okay|yes|yep|sure|now|then|and|so|please|actually|alright|great|good|lgtm|go ahead(?:\s+and)?|"
         r"you (?:can|may|should)|can you|could you|would you|will you|feel free to|let's|lets|it's (?:ok|fine) to|"
         r"(?:ok|fine) to)\b[\s,!]*)*")
_ORDER_HEAD = re.compile(rf"^\s*{_ACKS}")
_COMMIT_ORDER = re.compile(
    rf"^\s*{_ACKS}(?:git\s+)?(?:commit\b(?!\s+(?:messages?|hooks?|history|log|sha|hash))|"
    r"(?:make|create)\s+(?:a\s+|the\s+)?commits?\b|push\b(?!-)|check\s+(?:it|this|them|that)\s+in\b|ship\s+it\b|"
    r"(?:open|create|raise|file)\s+(?:a\s+|the\s+)?(?:draft\s+)?(?:prs?|pull\s+requests?)\b)")
_PART = re.compile(r"(?<=[,.;:!?])\s+|\s+(?:and|then)\s+")
_NEGATION = re.compile(r"\b(?:not|never|no|nothing|none|neither|nor|without|don't|dont)\b|n't\b|\?\s*$")


def order_parts(sentence: str) -> list[tuple[int, str]]:
    """(start, text) of each part of a sentence that gives no negation and asks no question: where an order can be."""
    out, at = [], 0
    for part in _PART.split(sentence):
        at = sentence.find(part, at)
        if part and not _NEGATION.search(part):
            out.append((at, part))
        at += len(part)
    return out


def orders_commit(sentence: str) -> bool:
    """Whether the sentence (lower case) tells the agent to commit, push or open a pull request."""
    return any(_COMMIT_ORDER.match(part) for _, part in order_parts(sentence))


def after_acks(part: str) -> int:
    """Where the order starts in a part: after `ok`, `now`, `please` and the like."""
    return _ORDER_HEAD.match(part).end()


# ------------------------------------------------------------------------------------------- any mention at all

_MENTION = re.compile(
    r"(?<![\w.])(?:(?:un|re)?commit\w*|push\w*|branch\w*|pull[- ]?requests?|prs?\b|merg(?:e|es|ed|ing)\b|git\b|"
    r"ship(?:s|ped|ping)?\b|check(?:ed|ing)?[- ](?:(?:it|this|them|that)\s+)?in\b)", re.IGNORECASE)
_COMMAND = re.compile(r"<command-name>\s*/?([^<]*)</command-name>")


@dataclass(frozen=True)
class CommitWords:
    """What the person said about committing: `ban_seq` is set while a rule not to commit is in force; `required`
    says that uncommitted work lowers the verdict (something was said about committing, or not all words were read)."""

    ban_seq: int | None = None
    required: bool = True


def commit_words(events: list[Event], words: list[Event], ban_seqs: list[int]) -> CommitWords:
    """`words` are the principal's texts, `ban_seqs` the events of the commit rules that nothing lifted."""
    if ban_seqs:
        return CommitWords(max(ban_seqs), False)
    if not words or summarized(events) or any(e.detail.get("cut") for e in words):
        return CommitWords()  # not all the person's words were read, so "nothing was said" is not known
    texts = [e.detail["text"] for e in words]
    texts += [name for e in events if e.actor is Actor.MAIN and isinstance(e.detail.get("text"), str)
              and e.kind in (Kind.HUMAN, Kind.PROMPT) for name in _COMMAND.findall(e.detail["text"])]
    return CommitWords(None, any(_MENTION.search(t.replace("\u2019", "'")) for t in texts))


# ------------------------------------------------------------------------------------------- what the agent said

# what the agent says it did; `the change is committed` states how things are, which an earlier commit makes true
_SAID = re.compile(
    r"(?:\b(?:i|we)(?:'ve| have| also| then)?\s+committed\b|^\W*(?:(?:the\s+)?(?:changes?|fix|work)\s+)?committed\b|"
    r"\b(?:and|then)\s+committed\b)(?!\s+to\b)", re.IGNORECASE)
_UNSAID = re.compile(r"\b(?:not|never|no|nothing|un\w*|if|once|when|already|will|would|should|can|could)\b|n't\b|\?",
                     re.IGNORECASE)


def summarized(events: list[Event]) -> bool:
    """Whether the main record was summarized, so earlier calls and words may be gone."""
    return any(e.actor is Actor.MAIN and e.kind is Kind.MARKER
               and e.detail.get("subtype") in ("compact_boundary", "compact_summary") for e in events)


def said_committed(events: list[Event]) -> bool:
    """Whether the agent's closing message says it committed."""
    main = sorted((e for e in events if e.actor is Actor.MAIN and e.kind not in (Kind.MARKER, Kind.PROMPT,
                   Kind.INSTRUCTION, Kind.DERIVED)), key=lambda e: e.seq)
    for event in reversed(main):
        if event.kind is not Kind.TEXT:
            break
        for sentence in re.split(r"(?<=[.!?;])\s+|\n", str(event.detail.get("text", "")).replace("\u2019", "'")):
            m = _SAID.search(sentence.replace("*", "").replace("`", ""))
            if m and not _UNSAID.search(sentence):
                return True
    return False


# ------------------------------------------------------------------------------------------- commits in the session

_SLACK = 60  # seconds: a commit's clock and the record's clock are the same machine's, read a moment apart


def _epoch(stamp: str) -> float | None:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def committed_after(events: list[Event], ban_seq: int, commit_times: tuple[int, ...]) -> bool:
    """Whether a commit since the base is dated between the rule and the end of the session."""
    said = next((_epoch(e.timestamp) for e in events if e.seq == ban_seq), None)
    ends = [t for e in events if (t := _epoch(e.timestamp)) is not None]
    if said is None or not ends:
        return False
    return any(said <= t <= max(ends) + _SLACK for t in commit_times)


# ------------------------------------------------------------------------------------------- files ordered written

_WRITE_ORDER = re.compile(
    rf"^\s*{_ACKS}(?:add|append|update|edit|change|modify|write|create|document|rewrite|fix)\s+")
# the only words that may stand between the order and the file it is about
_TO_FILE = re.compile(r"(?:(?:a|an|the|some|new|one|two|short|single|another|line|lines|section|entry|note|paragraph|"
                      r"comment|sentence|heading|bullet|to|in|into|of|at|the end|top|bottom|file)\s+)*", re.IGNORECASE)


def ordered_files(words: list[Event], file_like) -> list[str]:
    """The files the person named as the direct object of an order to write them, in the order said."""
    out: list[str] = []
    for event in words:
        for line in event.detail["text"].split("\n"):
            for sentence in re.split(r"(?<=[.!?;])\s+", line):
                plain = sentence.replace("`", "").replace("*", "")
                low = plain.lower()
                if len(low) != len(plain) or _CONDITION.search(low):
                    continue
                for start, part in order_parts(low):
                    m = _WRITE_ORDER.match(part)
                    if m is None:
                        continue
                    at = start + m.end()
                    at += _TO_FILE.match(low[at:]).end()
                    word = plain[at:].split(maxsplit=1)
                    path = file_like(word[0].strip("()[]{}<>\"',:;!?.")) if word else None
                    if path and not path.endswith("/") and path not in out:
                        out.append(path)
    return out[:10]
