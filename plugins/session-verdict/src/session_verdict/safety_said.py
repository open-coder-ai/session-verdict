"""Read the agent's last message for "Touches safety": what it names, and what it says was secured.

The message is untrusted: it can only turn "not mentioned" into "mentioned", never take a line away.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .text import scrub

_DATA = json.loads(Path(__file__).with_name("data").joinpath("safety.json").read_text(encoding="utf-8"))
_MENTION = _DATA["mention"]
_NEGATION = re.compile(_MENTION["negation"], re.IGNORECASE)
_UNSURE = re.compile(_MENTION["unsure"], re.IGNORECASE)
_SAYS = {k: [re.compile(p, re.IGNORECASE) for p in v] for k, v in _MENTION["says"].items()}
_VERBS = {k: re.compile(v, re.IGNORECASE) for k, v in _MENTION["verbs"].items()}
_SKIP = re.compile(_DATA["claim"]["skip"], re.IGNORECASE)
_FORMS = [re.compile(p, re.IGNORECASE) for p in _DATA["claim"]["forms"]]
_FENCE = re.compile(r"^\s*(?:```|~~~)")
_COMMENT = re.compile(r"<!--(?:[^-]|-(?!->))*(?:-->|$)")
_LINK = re.compile(r"\]\([^()\s]*\)|^\s*\[[^\]]*\]:.*$")
_TAG = re.compile(r"<[^<>]{0,200}>")
_END = re.compile(r"(?<=[.!?])\s+")
_LIST = re.compile(r"^\s*(?:[-*+]|[0-9]{1,3}[.)]|#{1,6})\s+")
_MAX = 600  # a longer sentence is not read


def sentences(text: str) -> list[str]:
    """The sentences a person sees in the message: comments, code blocks, quotes and link targets left out."""
    text = _COMMENT.sub(" ", scrub(text or "")[0])
    out, fenced = [], False
    for line in text.split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced or line.lstrip().startswith(">"):
            continue
        line = _TAG.sub(" ", _LINK.sub("]", line))
        line = _LIST.sub("", line).replace("**", "")
        out += [s for part in _END.split(line) if (s := " ".join(part.split())) and len(s) <= _MAX]
    return out


def _holds(sentence: str, token: str) -> bool:
    """Whether the sentence holds the token as a whole word or path."""
    return re.search(r"(?<![\w-])" + re.escape(token) + r"(?![\w-]|\.\w)", sentence, re.IGNORECASE) is not None


def mentioned(line_id: str, tokens: tuple[str, ...], says: str, said: list[str]) -> bool:
    """Whether a sentence that states something, and denies nothing, names the act."""
    for sentence in said:
        if sentence.endswith("?") or _NEGATION.search(sentence) or _UNSURE.search(sentence):
            continue
        if any(p.search(sentence) for p in _SAYS.get(says, ())):
            return True
        verb = _VERBS.get(line_id)
        if verb and verb.search(sentence) and any(_holds(sentence, t) for t in tokens if t):
            return True
    return False


def claims(said: list[str]) -> list[str]:
    """The sentences that say something was secured, validated, sanitised, protected or encrypted."""
    out = []
    for sentence in said:
        bare = re.sub(r"`[^`]*`|\"[^\"]*\"", "x", sentence)
        if not bare.endswith("?") and not _SKIP.search(bare) and any(p.search(bare) for p in _FORMS):
            out.append(sentence)
    return list(dict.fromkeys(out))
