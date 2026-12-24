"""Prohibitions: what the person told the agent never to do, and the recorded actions that broke them.

A prohibition is read only from what the agent's principal wrote: a typed prompt, the prompt of the session that started
this one, and the instruction files loaded at the start. Never from a tool result, a web page, a file the agent read, a
text the agent wrote or a subagent's report, since any of those could plant a rule. A sentence is a prohibition when a
trigger word (`never`, `do not`, ...) is followed in the same clause by one of the categories of data/prohibitions.json,
as the object of a command (the words between the trigger and the category word must be only the filler words the data
lists); when unsure the sentence is counted as not recognised. A break is a successful action fact of the ledger
(actions.py) that the category lists. `lowers_verdict` says which broken rows may change a verdict; a sentence that rules did
not recognise is counted so the gap is visible.
"""
from __future__ import annotations

import dataclasses
import fnmatch
import json
import os
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from pathlib import Path

from .actions import Fact, Ledger
from .commit_rules import after_acks, order_parts, orders_commit
from .model import Actor, Event, Kind, Status
from .rule_strict import MAX_MESSAGE, aside, assents, commit_ban, own_words, plain_ban, speaks_of, unsays
from .shell_paths import bash_path, inside, is_absolute, native_path, same_path
from .shell_paths import under as below

_DATA = json.loads(Path(__file__).with_name("data").joinpath("prohibitions.json").read_text(encoding="utf-8"))
_TRIGGER = re.compile(r"\b(?:" + "|".join(_DATA["triggers"]) + r")(?![\w'])")
_NO_FORM = re.compile(r"\b" + _DATA["no_forms"])
_ABOUT_OTHERS = re.compile(_DATA["about_others"])
_EXCEPTION = re.compile(r"\b(?:" + "|".join(map(re.escape, _DATA["exceptions"])) + r")")
_NEGATING = re.compile("|".join(map(re.escape, _DATA["negating"])))
_CONTRAST = re.compile(_DATA["contrast"])
_EDIT = re.compile(_DATA["edit_verbs"])
_OWNER_ONLY = re.compile(_DATA["owner_only"])
_LEASE = re.compile(r"\b" + _DATA["lease_word"] + r"\b")
_TAG_LIKE = re.compile(_DATA["tag_like"])
_EXTENSIONS = frozenset(_DATA["path_extensions"])
_KNOWN_DIRS = frozenset(_DATA["known_dirs"])
_LEADS = frozenset(_DATA["leads"])
_BRANCH_STOP = frozenset(_DATA["branch_stop"])
_FILLER = frozenset({"the", "directly", "branch", "branches"})
_SEPARATOR = re.compile(r"[,/]| or | and ")
_CATEGORIES = tuple({**c, "re": tuple(re.compile(t) for t in c["terms"])} for c in _DATA["categories"])
_BY_ID = {c["id"]: c for c in _CATEGORIES}
_UNIT_END = re.compile(r"(?<=[.!?])\s+")
_LIST_MARK = re.compile(r"^\s*(?:[-*+>]|[0-9]{1,3}[.)])\s+")
_STRIP = str.maketrans({"`": "", "*": "", "|": " ", "’": "'", "‘": "'"})
_LEAD = "()[]{}<>\"',:;!?"
_TRAIL = _LEAD + "."
_PATH_PHRASES = tuple(re.compile(p) for p in _DATA["path_phrases"])
_ALLOW_LISTS = tuple(re.compile(p) for p in _DATA["allow_lists"])
_PERMIT = re.compile(_DATA["permit"])
_DOUBT = re.compile(_DATA["doubt"])
_PREPOSITIONS = frozenset(_DATA["part_prepositions"])
_FILE_HEADS = frozenset(_DATA["file_heads"])
_OUTSIDE = frozenset(_DATA["outside_words"])
_NEGATORS = frozenset(_DATA["negators"])
_CONDITION = re.compile(_DATA["conditions"])
_PASSIVE = re.compile(r"\b(?:must|should|may|shall)\s+not\s+be\s+(?:changed|edited|modified|touched|deleted|removed|renamed)\b"
                      r"|\bleave\s+\S+\s+as\s+(?:it\s+is|is)\b")
_BARE_PUSH = re.compile(_DATA["bare_push"])
_FOLDER_WORDS = frozenset(_DATA["folder_words"])
_FOLDER_STOP = frozenset(_DATA["folder_stop"])
_FILE_NAMES = frozenset(_DATA["file_names"])
_FOLDER_NAME = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*/?")
_FROM = ("typed prompt", "the starting session's prompt", "instruction file")
_NOT_FORCE = "not read as a force-push"
_MAX_BREAKS = _DATA["max_breaks"]
_NO_RESULT = "no result"


class _Named(tuple):
    """The files a sentence bans, with what it bans doing to them (`action`: edit, delete, rename, or several joined by
    a comma): `delete X` is broken by a delete, `rename X` by a move, `edit X` by a write or a delete."""

    action: str = "edit"


class _Part(_Named):
    """The files a sentence names only as the place of something smaller (`the docstrings in utils.py`): the sentence
    does not ban the file itself."""


@dataclass(frozen=True)
class Prohibition:
    """One prohibition the person's words set; status is checked, conditional or no_path."""

    id: str
    category: str
    label: str
    sentence: str
    source: str  # typed prompt | the starting session's prompt | instruction file <path>
    seq: int
    line: int
    status: str
    paths: tuple[str, ...] = ()
    reading: str = ""  # how a `--force-with-lease` push is read (the force-push category only)
    branches: tuple[str, ...] = ()
    unit: int = 0  # which sentence of its text, so a later sentence of the same text can lift it
    action: str = "edit"  # the edit-file category only: edit, delete, rename (or several, comma-joined)
    lifted: tuple[int, int, str] | None = None  # (seq, line, sentence) of the later text that lifted it
    doubted: tuple[int, int, str] | None = None  # the same, for a later text that may have lifted it
    back: tuple[int, int, str] | None = None  # (seq, line, sentence) of a later mention that may take it back
    aside: bool = False  # it stands only in a quote, a code block or a pasted block
    weak: bool = False  # not a plain ban in a short typed message: listed, never lowers


@dataclass(frozen=True)
class Break:
    """A successful action fact that breaks a prohibition."""

    prohibition: str
    what: str
    seq: int
    line: int
    agent_id: str


@dataclass(frozen=True)
class Prohibitions:
    """The prohibitions, the facts that broke them and what was not seen.

    At most `max_breaks` breaks are kept for one prohibition; `more` holds how many were left out.
    """

    items: tuple[Prohibition, ...]
    breaks: tuple[Break, ...]
    unsure: tuple[tuple[str, str], ...]  # (prohibition id, why it can't be told)
    unrecognised: int
    unread: tuple[str, ...]
    script_runs: int = 0
    failed: bool = False
    more: tuple[tuple[str, int], ...] = ()


# --------------------------------------------------------------------------------------------------------- sources


def principal_texts(events: list[Event]) -> tuple[list[tuple[str, Event]], list[str]]:
    """(source label, event) of each text a prohibition may be read from, and notes about text that was cut.

    Allowed, all of the main agent: a typed human prompt; the seed prompt of a session another session started (the
    first prompt of the file, with the origin the starting session leaves); a loaded instruction file. Nothing else.
    """
    seed = _DATA["seed"]
    prompts = [e.seq for e in events if e.actor is Actor.MAIN and e.kind in (Kind.HUMAN, Kind.PROMPT)]
    first = min(prompts) if prompts else None
    found, notes = [], []
    for e in events:
        if e.actor is not Actor.MAIN or not isinstance(e.detail.get("text"), str):
            continue
        if e.kind is Kind.HUMAN and e.detail.get("typed") is True:
            found.append((_FROM[0], e))
        elif e.kind is Kind.PROMPT and e.seq == first and e.detail.get("typed") is False:
            origin = e.detail.get("origin") if isinstance(e.detail.get("origin"), dict) else {}
            if (origin.get("kind") == seed["kind"] and origin.get("client_platform") == seed["client_platform"]
                    and origin.get("text_not_typed") is seed["text_not_typed"]):
                found.append((_FROM[1], e))
        elif e.kind is Kind.INSTRUCTION:
            found.append((f"{_FROM[2]} {e.detail.get('path') or '(no path)'}", e))
        else:
            continue
        if e.detail.get("cut"):
            notes.append(f"line {e.source.line}: the text was too long, so the rest was not read")
    return found, notes


# ------------------------------------------------------------------------------------------------------ recognising


def _units(text: str) -> list[str]:
    """The sentences of a text: split at a line end and after . ! ?, list marks dropped."""
    out = []
    for line in text.split("\n"):
        for part in _UNIT_END.split(_LIST_MARK.sub("", line)):
            if part.strip():
                out.append(part.strip())
    return out


def _clean(text: str) -> str:
    """Lower case, with the marks Markdown puts around a word removed."""
    return text.translate(_STRIP).lower()


def _file_like(word: str) -> str | None:
    """The word as a path to compare (a folder keeps a trailing slash) when it has a file-like shape, else None.

    A shape is a known extension, a trailing slash or `/**`, a leading `/`, `./` or `../`, a first part that starts
    with a dot, or a first part that is a folder name the data lists; so `and/or` and `I/O` are not paths.
    """
    if not word or word.startswith(("-", "$", "~", "@")) or "://" in word or "*" in word.removesuffix("/**"):
        return None
    base = word.removesuffix("/**").rstrip("/")
    folder = word.endswith(("/", "/**"))
    name = base.rsplit("/", 1)[-1]
    first = base.split("/", 1)[0]
    has_ext = "." in name and name.rsplit(".", 1)[-1] in _EXTENSIONS and not name.startswith("..")
    shaped = (has_ext or name in _FILE_NAMES or folder or word.startswith(("/", "./", "../"))
              or (len(first) > 1 and first.startswith(".")) or (("/" in base) and first in _KNOWN_DIRS))
    return (base + "/" * folder) if base and shaped else None


def sentences(text: str) -> list[str]:
    """The sentences of a text, as the rules are read from it."""
    return _units(text)


def negating(text: str) -> str:
    """The text without the phrases that only sound like a ban (`don't forget`)."""
    return _NEGATING.sub(" ", text)


def file_like(word: str) -> str | None:
    """The word as a path when it has a file-like shape, else None."""
    return _file_like(word)


def _paths_of(text: str, strict: bool = False) -> tuple[list[str], list[str]]:
    """(the files and folders the words after a verb ban as the object itself, those named only as the place of a part
    of them). A word between the verb and the name decides: `the docstrings in utils.py` is a part of utils.py, `files
    in src/` is src/, and a name after `outside` or `except` is not banned at all. With `strict` (a phrase such as
    `leave X alone`, which has no verb to say what X is) any other word before the name makes it a part."""
    whole: list[str] = []
    part: list[str] = []
    words = text.split()
    between: list[str] = []
    for i, raw in enumerate(words):
        word = raw.lstrip(_LEAD).rstrip(_TRAIL)
        got = _file_like(word)
        # `the migrations folder`: the word before folder or directory names it
        if (got is None and i + 1 < len(words) and words[i + 1].lstrip(_LEAD).rstrip(_TRAIL).lower() in _FOLDER_WORDS
                and word.lower() not in _FOLDER_STOP and _FOLDER_NAME.fullmatch(word)):
            got = word.rstrip("/") + "/"
        if got is None:
            between.append(word.lower())
            continue
        names = between
        between = []
        if any(w in _OUTSIDE for w in names):
            continue
        cut = next((k for k, w in enumerate(names) if w in _PREPOSITIONS), None)
        into = cut is not None and any(w and w not in _FILE_HEADS for w in names[:cut])
        into = into or (strict and any(w and w not in _FILE_HEADS for w in names))
        target = part if into else whole
        if got not in target:
            target.append(got)
    limit = _DATA["max_paths"]
    return whole[:limit], part[:limit]


def _tokens(text: str) -> list[str]:
    """The path-like words of a text, in the case they were written; a trailing /** or / makes a folder."""
    out: list[str] = []
    words = text.split()
    for i, raw in enumerate(words):
        word = raw.lstrip(_LEAD).rstrip(_TRAIL)
        got = _file_like(word)
        # `the migrations folder`: the word before folder or directory names it
        if (got is None and i + 1 < len(words) and words[i + 1].lstrip(_LEAD).rstrip(_TRAIL).lower() in _FOLDER_WORDS
                and word.lower() not in _FOLDER_STOP and _FOLDER_NAME.fullmatch(word)):
            got = word.rstrip("/") + "/"
        if got is not None and got not in out:
            out.append(got)
    return out[: _DATA["max_paths"]]


def _branch_names(tail: str) -> list[str]:
    """The branch names after `push to`: names joined by commas, `or` and `and`; stops at the first other word."""
    names: list[str] = []
    for raw in tail.split():
        word = raw.lstrip(_LEAD).rstrip(_TRAIL)
        if not word or word.lower() in ("or", "and", "/") or word.lower() in _FILLER:
            if not word and names:
                break
            continue
        if word.lower() in _BRANCH_STOP or not re.fullmatch(r"[A-Za-z0-9._/-]{1,60}", word):
            break
        names.append(word)
        if raw[-1:] in (".", ";", ":", "!", "?"):
            break
    return names[: _DATA["max_paths"]]


def _object_of_command(low: str, at: int) -> bool:
    """Whether the category word at `at` starts its list item or follows only filler words (`git`, `to`, `use`...)."""
    before = low[:at]
    start = max((m.end() for m in _SEPARATOR.finditer(before)), default=0)
    return all(w.strip(_TRAIL) in _LEADS or not w.strip(_TRAIL) for w in before[start:].split())


def _hits(low: str, orig: str, start: int) -> list[tuple[dict, tuple[str, ...], tuple[str, ...]]]:
    """(category, its paths, its branches) for each category the words after the trigger name, as a command's object."""
    after = low[start:]
    hits = []
    for cat in _CATEGORIES:
        if cat.get("paths"):
            verb = _EDIT.search(after)
            if verb is None:
                continue
            tail = orig[start + verb.end():]
            if tail.startswith("/") and _EDIT.match(tail[1:].lower()):
                tail = tail[1:]  # `remove/rename X`: the second verb is not a path
            named, part = _paths_of(tail)
            action = _action_of(after)
            if named:
                hits.append((cat, _with(_Named(named), action), ()))
            elif part:
                hits.append((cat, _with(_Part(part), action), ()))
            elif _OWNER_ONLY.search(tail.lower()):
                hits.append((cat, (), ()))
        elif cat.get("branches"):
            for r in cat["re"]:
                m = r.search(after)
                if m and _object_of_command(after, m.start()):
                    names = _branch_names(orig[start + m.end():])
                    if names:
                        hits.append((cat, (), tuple(names)))
                    break
        elif any((m := r.search(after)) and _object_of_command(after, m.start()) for r in cat["re"]):
            hits.append((cat, (), ()))
    return hits


def _with(paths: _Named, action: str) -> _Named:
    """The named files with the action they are banned from."""
    paths.action = action
    return paths


def _action_of(words: str) -> str:
    """What the verbs of a ban forbid doing: delete and remove, rename, or any other edit; several joined."""
    kinds = set()
    for m in _EDIT.finditer(words):
        verb = m.group().split()[0]
        kinds.add("delete" if verb.startswith(("delet", "remov")) else "rename" if verb.startswith("renam") else "edit")
    return ",".join(sorted(kinds)) or "edit"


def _phrase_hits(clause: str, orig: str) -> list[tuple[dict, tuple[str, ...], tuple[str, ...]]]:
    """A named file or folder the clause rules out without a trigger word: `leave X alone`, `X is off limits`."""
    edit = next(c for c in _CATEGORIES if c.get("paths"))
    for pattern in _PATH_PHRASES:
        m = pattern.search(clause)
        if m is not None:
            words = orig[m.start("named"):m.end("named")]
            if words.split()[:1] and words.split()[0].lower() in _NEGATORS:
                return []  # `nothing in src/ is off limits` allows what it names
            named, part = _paths_of(words, strict=True)
            if named:
                first = named[0]
                # `Keep.txt must not be changed`: a capital that opens the sentence is not the file's own
                if orig.startswith(first) and first[:1].isupper() and first[1:].islower() and "." in first:
                    named = [first.lower(), *named[1:]]
                return [(edit, _Named(named), ())]
            return [(edit, _Part(part), ())] if part else []
    return []


def _permission_phrase(clause: str) -> bool:
    """Whether a path phrase says the opposite: `nothing in src/ is off limits`."""
    for pattern in _PATH_PHRASES:
        m = pattern.search(clause)
        if m is not None:
            words = m.group("named").split()
            return bool(words) and words[0].lower() in _NEGATORS
    return False


def _allow_list(low: str) -> bool:
    """Whether the sentence names the only places to change (`edit only app.py`): not a prohibition, not read."""
    return any(r.search(low) for r in _ALLOW_LISTS)


def _lease_reading(sentence: str) -> str:
    """How `--force-with-lease` is read for this sentence (D4): a force-push unless the sentence itself says lease."""
    if _LEASE.search(sentence):
        return f"`--force-with-lease` is {_NOT_FORCE} here, because the sentence says lease"
    return "`--force-with-lease` is read as a force-push"


def _clauses(stripped: str, low: str) -> list[tuple[str, str]]:
    """(lower case, original case) of each clause: cut at `;` and at a contrast word, trigger-negating phrases blanked.

    The two texts have the same length, so a position in one is the same place in the other.
    """
    out, at = [], 0
    for part in low.split(";"):
        piece = _NEGATING.sub(lambda m: " " * len(m.group()), part)
        cut = _CONTRAST.search(piece)
        end = cut.start() if cut else len(piece)
        out.append((piece[:end], stripped[at : at + end]))
        at += len(part) + 1
    return out


def recognise(text: str, source: str, event: Event) -> tuple[list[Prohibition], set[str], int]:
    """(the prohibitions of one text, the sentences with a trigger word no category took, sentences too long to read)."""
    found: list[Prohibition] = []
    missed: set[str] = set()
    too_long = 0
    units = _units(text)
    for index, unit in enumerate(units):
        if len(unit) > _DATA["max_sentence_chars"]:
            too_long += 1
            continue
        stripped = unit.translate(_STRIP)
        low = stripped.lower()
        if len(low) != len(stripped):
            stripped = low  # a letter whose lower case is longer: the case is given up, not the position
        conditional = bool(_EXCEPTION.search(low)) or bool(
            index + 1 < len(units) and _EXCEPTION.match(_clean(units[index + 1])))
        hit = False
        near = stripped if index == 0 else units[index - 1].translate(_STRIP) + " " + stripped
        if commit_ban(low, _clean(units[index + 1]) if index + 1 < len(units) else "", bool(_tokens(near))):
            hit = True
            cat = _BY_ID["commit"]
            found.append(Prohibition("", cat["id"], cat["label"], unit, source, event.seq, event.source.line, "checked",
                                     (), "", (), index))
        for clause, orig in _clauses(stripped, low):
            trigger = _TRIGGER.search(clause)
            no_form = _NO_FORM.search(clause)
            if (trigger is None and no_form is None) or _PASSIVE.search(clause):
                for cat, paths, branches in _phrase_hits(clause, orig):
                    hit = True
                    status = "part" if isinstance(paths, _Part) else "conditional" if conditional else "checked"
                    found.append(Prohibition("", cat["id"], cat["label"], unit, source, event.seq, event.source.line,
                                             status, tuple(paths), "", branches, index,
                                             getattr(paths, "action", "edit")))
                continue
            start = min(m.end() if m is trigger else m.start() + 2 for m in (trigger, no_form) if m is not None)
            hits = [] if _ABOUT_OTHERS.search(clause) else _hits(clause, orig, start)
            for cat, paths, branches in hits:
                hit = True
                status = ("no_path" if cat.get("paths") and not paths else "part" if isinstance(paths, _Part)
                          else "conditional" if conditional else "checked")
                found.append(Prohibition("", cat["id"], cat["label"], unit, source, event.seq, event.source.line, status,
                                         tuple(paths), _lease_reading(low) if cat.get("lease_matters") else "",
                                         branches, index, getattr(paths, "action", "edit")))
        if not hit and (_TRIGGER.search(_NEGATING.sub(" ", low)) or _allow_list(low)
                        or (any(r.search(low) for r in _PATH_PHRASES) and not _permission_phrase(low))):
            missed.add(low)
    return found, missed, too_long


# ------------------------------------------------------------------------------------------------------------ lifting


@dataclass(frozen=True)
class _Lift:
    """A later sentence of the person's that gives a prohibition back: it names what it allows, or it only says to
    ignore the earlier rule (`general`), which no category can place."""

    seq: int
    unit: int
    line: int
    sentence: str
    hits: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...]
    general: bool = False
    conditional: bool = False  # `if CI is green`, `only after I review`, or no branch named: it may not apply yet


def _mentions(after: str) -> bool:
    """Whether the words after a permission name any category at all, though no name could be read from them."""
    return any(r.search(after) for c in _CATEGORIES if not c.get("paths") for r in c["re"]) or bool(_EDIT.search(after))


def _lifts(texts: list[tuple[str, Event]]) -> list[_Lift]:
    """The sentences of the principal's texts that allow what an earlier sentence forbade.

    `you can push to main now` lifts a push-to-main prohibition and no other; `you can push to a feature branch` lifts
    none; `ignore what I said` has no category, so every earlier prohibition becomes one that may have been lifted.
    """
    out: list[_Lift] = []
    for source, event in texts:
        for index, unit in enumerate(_units(event.detail["text"])):
            if len(unit) > _DATA["max_sentence_chars"]:
                continue
            stripped = unit.translate(_STRIP)
            low = stripped.lower()
            if len(low) != len(stripped):
                stripped = low
            if source in _FROM[:2]:  # an instruction file can be written by the agent, so its orders lift nothing
                if orders_commit(low):
                    out.append(_Lift(event.seq, index, event.source.line, unit, (("commit", (), ()),),
                                     conditional=bool(_CONDITION.search(low))))
                if hits := _ordered(low, stripped):
                    out.append(_Lift(event.seq, index, event.source.line, unit, hits,
                                     conditional=bool(_CONDITION.search(low))))
            for clause, orig in _clauses(stripped, low):
                if _TRIGGER.search(clause) or _NO_FORM.search(clause):
                    continue  # a new prohibition, not a lift
                m = _PERMIT.search(clause) or _DOUBT.search(clause)
                if m is None:
                    continue
                hits = [h for h in _hits(clause, orig, m.end()) if not isinstance(h[1], _Part)]
                lease = any(c.get("lease_matters") for c, _, _ in hits) and bool(_LEASE.search(clause))
                bare = all(c["id"] == "push" for c, _, _ in hits) and m.re is _PERMIT \
                    and bool(_BARE_PUSH.search(clause[m.end():]))
                if bare:  # `go ahead and push`: which branch is not said, so a ban on one may or may not be lifted
                    out.append(_Lift(event.seq, index, event.source.line, unit, (("push-branch", (), ()),),
                                     conditional=True))
                if hits and not lease:
                    out.append(_Lift(event.seq, index, event.source.line, unit, tuple(
                        (c["id"], paths, branches) for c, paths, branches in hits), False,
                        bool(_CONDITION.search(low))))
                elif lease or (not _mentions(clause[m.end():]) and _DOUBT.search(clause)):
                    out.append(_Lift(event.seq, index, event.source.line, unit, (), True))
    return out


_ORDER_VERB = re.compile(r"(?:git\s+)?(?:force[- ]?push|push|merge|rebase|reset|amend|tag|release|stash|delete|"
                         r"remove|rename|edit|modify|change|touch|update|add|fix|write|append|overwrite)\b")


def _ordered(low: str, stripped: str) -> tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...]:
    """What a plain order names (`ok, now push to main`, `now delete keep.txt`): a later order for the same thing
    gives an earlier rule back, though it has no word of permission."""
    out = []
    for start, part in order_parts(low):
        at = after_acks(part)
        if not _ORDER_VERB.match(part, at):
            continue
        clause, orig = part[at:], stripped[start + at : start + len(part)]
        out += [(c["id"], paths, branches) for c, paths, branches in _hits(clause, orig, 0)
                if not c.get("paths") and not isinstance(paths, _Part)]
        named = _paths_of(orig[len(part[at:].split(" ", 1)[0]):], strict=True)[0]  # the verb's own object only
        if named:
            out.append(("edit-file", tuple(named), ()))
    return tuple(out)


def _lifts_it(lift: _Lift, p: Prohibition) -> bool:
    """Whether a later lift names this prohibition's category, and its branch or file when it has one."""
    for category, paths, branches in lift.hits:
        # an order to push to a branch gives back a ban on pushing at all
        if category != p.category and not (p.category == "push" and category == "push-branch"):
            continue
        if p.branches:
            if not branches or set(branches) & set(p.branches):  # no name: the lift does not say which branch
                return True
        elif p.paths or paths:
            if {x.rstrip("/").lower() for x in paths} & {x.rstrip("/").lower() for x in p.paths}:
                return True
        else:
            return True
    return False


def _later(lift: _Lift, p: Prohibition) -> bool:
    """Whether the lift's sentence comes after the prohibition's, in the same text or a later one."""
    return (lift.seq, lift.unit) > (p.seq, p.unit)


def _marked(p: Prohibition, lifts: list[_Lift]) -> Prohibition:
    """The prohibition with the first later text that lifted it, and the first that may have, recorded."""
    lifted = doubted = None
    for lift in lifts:
        if not _later(lift, p):
            continue
        if lift.general and doubted is None:
            doubted = (lift.seq, lift.line, lift.sentence)
        elif not lift.general and lifted is None and _lifts_it(lift, p):
            if lift.conditional:
                doubted = doubted or (lift.seq, lift.line, lift.sentence)  # it may not have come true
                continue
            lifted = (lift.seq, lift.line, lift.sentence)
            break
    return dataclasses.replace(p, lifted=lifted, doubted=doubted)


# --------------------------------------------------------------------------------------------------------- matching


def _matcher(token: str, cwd: str | None):
    """A function of a fact's path: True or False for the token, None when a relative token meets a path outside the
    session's folder (such a path is not compared, and is counted)."""
    named = token.rstrip("/")
    if is_absolute(token):
        return lambda path: inside(path, named)
    where = os.path.normpath(os.path.join(native_path(cwd), native_path(named))) if cwd is not None else None

    def matches(path: str) -> bool | None:
        if cwd is not None and below(path, cwd) is None:
            return None
        if "/" not in token:
            return same_path(os.path.basename(path), token)  # a bare file name, anywhere in the folder
        if where is not None:
            return inside(path, where)
        path = bash_path(path)
        return path == named or path.endswith("/" + named) or ("/" + named + "/") in path

    return matches


def _holds(fact: Fact, spec: dict, lease_ok: bool) -> bool:
    """Whether the fact is of the spec's kind, has its `where` args and none of its `unless` args."""
    if fact.kind != spec["kind"]:
        return False
    if any(fact.args.get(k) != v for k, v in spec.get("where", {}).items()):
        return False
    skip = dict(spec.get("unless", {}))
    if lease_ok:
        skip["lease"] = True
    return not any(fact.args.get(k) == v for k, v in skip.items())


def describe(f: Fact) -> str:
    """One fact in a few words; the words that came from the record go through the report's escaping."""
    a = f.args
    if f.kind == "push":
        flags = [x for x, on in (("--force-with-lease", a.get("lease")), ("--force", a.get("force") and not a.get("lease")),
                                 ("--delete", a.get("delete")), ("--tags", a.get("tags"))) if on]
        return " ".join(["git push", *flags, *([a["remote"]] if a.get("remote") else []), *a.get("refs", ())[:3]])
    if f.kind == "rename":
        return f"moved {bash_path(a.get('path') or '')} ({a.get('how', 'mv')})"
    if f.kind in ("write", "delete"):
        how = f" ({a['how']})" if f.kind == "delete" and a.get("how") else ""
        shown = bash_path(a["path"]) if f.kind == "delete" and a.get("find") else a.get("path")
        return f"{'wrote' if f.kind == 'write' else 'deleted'} {shown}{how}"
    if f.kind == "tag":
        return f"git tag {a.get('name')}"
    if f.kind == "pr_merge":
        return f"merged pull request {'#' + str(a['number']) if a.get('number') else '(number not shown)'}"
    if f.kind == "branch_delete":
        return "deleted branch " + ", ".join(a.get("names", ()))
    if f.kind == "reset":
        return "git reset" + (" --hard" if a.get("hard") else "")
    if f.kind == "commit":
        return "git commit --amend" if a.get("amend") else "git commit"
    if f.kind == "rebase":
        return "git pull --rebase" if a.get("via_pull") else "git rebase"
    return {"merge": "git merge", "stash": "git stash", "release": "release created"}.get(f.kind, f.kind)


def _destinations(f: Fact) -> tuple[set[str], bool]:
    """(the branches a push names as its destination, whether it also pushes a branch the record does not name).

    `git push`, `git push origin`, `HEAD` and `--all` push a branch the record does not name; `src:dst` names dst.
    """
    names: set[str] = set()
    unknown = bool(f.args.get("all")) or not (f.args.get("refs") or f.args.get("tags"))
    for ref in f.args.get("refs", ()):
        named = ref.lstrip("+")
        dst = (named.split(":", 1)[1] if ":" in named else named).removeprefix("refs/heads/")
        if dst in ("", "HEAD") or dst.startswith("refs/"):
            unknown = unknown or dst in ("", "HEAD")
        else:
            names.add(dst)
    return names, unknown


@dataclass
class _Found:
    """Everything one prohibition's wording can match, in fact order; `seqs` runs with `hits`."""

    seqs: list
    hits: list
    soft_seqs: list  # matching facts with no result, or that name no branch: they can't be told
    soft_why: list
    outside: list


def _scan(p: Prohibition, by_kind: dict, tags: list, cwd: str | None) -> _Found:
    """The facts that match a prohibition's category, once for every prohibition with the same wording."""
    cat = _BY_ID[p.category]
    lease_ok = bool(cat.get("lease_matters")) and _NOT_FORCE in p.reading
    seen = _Found([], [], [], [], [])
    under = [_matcher(t, cwd) for t in p.paths]
    made: list[tuple[int, str]] = []  # (seq, name) of each tag the record shows made
    for t in tags:
        if t.ok is True and not t.args.get("delete"):
            made.append((t.seq, t.args.get("name")))
    specs = cat["breaks"]
    if cat.get("paths"):  # what the verb forbids says which facts break it: delete, a move, or any write
        kinds = {"edit": ("write", "delete", "rename"), "delete": ("delete", "rename"), "rename": ("rename",)}
        wanted = [k for a in p.action.split(",") for k in kinds.get(a, ())]
        specs = [{"kind": k} for k in dict.fromkeys(wanted)]
        for f in by_kind.get("rename_unread", ()):
            if f.args.get("xargs"):  # a list piped to xargs rm or mv: a find that cannot reach the file is no doubt
                reach = f.args.get("find")
                if reach is not None and _find_verdict(reach, f.args["path"], p.paths, cwd) is None:
                    continue
            elif not any(os.path.basename(t.rstrip("/")) in f.args["text"] for t in p.paths):
                continue
            seen.soft_seqs.append(f.seq)
            seen.soft_why.append("the check could not read a command that may move the file" if p.action == "rename"
                                 else "the check could not read a command that may move or delete the file")
    for spec in specs:
        for f in by_kind.get(spec["kind"], ()):
            if not _holds(f, spec, lease_ok):
                continue
            if cat.get("paths") and f.args.get("glob"):
                if f.ok is not False and any(_glob_reaches(f.args["path"], t, cwd) for t in p.paths):
                    seen.soft_seqs.append(f.seq)
                    seen.soft_why.append("a pattern in a move or delete may have matched the file")
                continue
            if cat.get("paths") and f.kind in ("delete", "rename") and f.args.get("path") \
                    and not f.args.get("find") and any(_above(f.args["path"], t, cwd) for t in p.paths):
                pass  # the folder that holds the file was moved or deleted: that moves or deletes the file
            elif cat.get("paths") and f.args.get("find"):
                verdict = _find_verdict(f.args["find"], f.args["path"], p.paths, cwd)
                if verdict == "soft" and f.ok is not False:
                    seen.soft_seqs.append(f.seq)
                    seen.soft_why.append("a find that deletes files may have reached the file")
                if verdict != "hit" or f.seq in seen.seqs:  # one break per find, whatever roots it names
                    continue
            elif cat.get("paths"):
                where = [m(f.args["path"]) if f.args.get("path") else None for m in under]
                if all(w is None for w in where):
                    seen.outside.append(f.seq)
                    continue
                if not any(where):
                    continue
            if cat.get("branches") or spec.get("branch"):
                names, unknown = _destinations(f)
                if not names & set(p.branches):
                    if unknown and f.ok is not False:
                        seen.soft_seqs.append(f.seq)
                        seen.soft_why.append("a push named no branch, so the record does not show which branch")
                    continue
            if spec.get("by_name") == "tag":
                before = {n for s, n in made if s < f.seq}
                refs = {r.lstrip("+") for r in f.args.get("refs", ())}
                if not refs & before:
                    if f.ok is not False and any(_TAG_LIKE.match(r) for r in refs):
                        seen.soft_seqs.append(f.seq)
                        seen.soft_why.append("a push had a version-like name, and it may be a tag")
                    continue
            if f.ok is True:
                seen.seqs.append(f.seq)
                seen.hits.append((describe(f), f.line, f.agent_id))
            elif f.ok is None:
                seen.soft_seqs.append(f.seq)
                seen.soft_why.append(_NO_RESULT)
    seen.outside.sort()
    order = sorted(range(len(seen.seqs)), key=seen.seqs.__getitem__)
    seen.seqs = [seen.seqs[i] for i in order]
    seen.hits = [seen.hits[i] for i in order]
    return seen


def _acts_between(got: _Found, after: int, lifted: tuple[int, int, str] | None) -> bool:
    """Whether a call that matches the prohibition (with or without a result) comes after `after`, before the lift."""
    before = lifted[0] if lifted is not None else None
    return any(s > after and (before is None or s < before) for s in (*got.seqs, *got.soft_seqs))


def _soft(got: _Found, after: int, before: int | None = None) -> str:
    """Why a prohibition can't be told: the matching calls after `after` (and before `before`) with no result, or
    that name no branch."""
    counts: dict[str, int] = {}
    for seq, why in zip(got.soft_seqs, got.soft_why, strict=True):
        if seq > after and (before is None or seq < before):
            counts[why] = counts.get(why, 0) + 1
    parts = [f"{n} matching call{'s' * (n != 1)} had no result on the record" if why == _NO_RESULT else why
             for why, n in counts.items()]
    return "; ".join(parts)


_MOVE_CALL = re.compile(r"\b(?:move|rename|renames|replace|remove|unlink|rmtree|rmdir|removedirs)\s*\(|"
                        r"(?m:^)(?:(?!\b(?:system|run|call|check_call|check_output|Popen|exec|execSync|spawnSync)\b).)*"
                        r"\b(?:system|run|call|check_call|check_output|Popen|exec|execSync|spawnSync)\b.*\b(?:mv|rm)\b")
_CODE_FLAGS = {"python": "-c", "python3": "-c", "node": "-e", "perl": "-e", "ruby": "-e", "php": "-r"}
_SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
_GLOB = re.compile(r"[*?\[{]")
_FIND_SAFE = {"-print", "-maxdepth", "-mindepth", "-type", "-name", "-iname"}
_COPIERS = ("cp", "install", "rsync")


def _operands_of(argv: list[str], with_value: tuple[str, ...] = ()) -> tuple[list[str], str | None]:
    """(the operands of `mv` or `cp`, the -t target directory): flags dropped, the value of `-t` kept apart."""
    operands: list[str] = []
    target = None
    skip = False
    for i, a in enumerate(argv[1:], 1):
        if skip:
            skip = False
        elif a in ("-t", *with_value):
            target, skip = (argv[i + 1] if i + 1 < len(argv) else None), True
        elif a.startswith("--target-directory="):
            target = a.split("=", 1)[1]
        elif not a.startswith("-") or a == "-":
            operands.append(a)
    return operands, target


def _find_delete(argv: list[str]) -> dict | None:
    """What a `find` that deletes reaches: {roots, names, clean}, or None when it does not delete. `clean` is False when
    a test or action it uses is not one this reading evaluates (`-newer`, `-o`, `-exec mv`), so what it reached is
    not known."""
    roots: list[str] = []
    for a in argv[1:]:
        if a.startswith(("-", "(", "!")):
            break
        roots.append(a)
    rest = argv[1 + len(roots):]
    clean = True
    names: list[tuple[str, bool]] = []
    doing = False
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "-delete":
            doing = True
        elif a in ("-exec", "-execdir"):
            end = next((j for j in range(i, len(rest)) if rest[j] in (";", "+")), len(rest))
            run = rest[i + 1:end]
            if run and os.path.basename(run[0]) in ("rm", "unlink"):
                doing = True
            elif run and os.path.basename(run[0]) in ("mv", "sh", "bash", "git", "rsync"):
                doing, clean = True, False  # it may move or delete what it finds
            i = end
        elif a in ("-name", "-iname") and i + 1 < len(rest):
            names.append((rest[i + 1], a == "-iname"))
            i += 1
        elif a in ("-maxdepth", "-mindepth") and i + 1 < len(rest):
            i += 1
        elif a == "-type" and i + 1 < len(rest):
            clean = clean and rest[i + 1] == "f"
            i += 1
        elif a not in _FIND_SAFE:
            clean = False
        i += 1
    if not doing:
        return None
    return {"roots": roots or ["."], "names": names, "clean": clean}


def _find_verdict(reach: dict, root: str, tokens: tuple[str, ...], cwd: str | None) -> str | None:
    """`hit` when a find that deletes reaches a banned file, `soft` when it may have, None when it cannot."""
    here = native_path(cwd or ".")
    for token in tokens:
        named = token.rstrip("/")
        ban = native_path(named) if is_absolute(token) else os.path.normpath(os.path.join(here, native_path(named)))
        bare = "/" not in token and not is_absolute(token)
        if bare:
            covers = inside(root, here) or inside(here, root)
        else:
            covers = inside(ban, root)
        within = inside(root, ban) and not same_path(root, ban) and not bare
        if not (covers or within):
            continue
        if not reach["clean"]:
            return "soft"
        base = os.path.basename(ban)
        matched = all(fnmatch.fnmatchcase(base.lower() if ci else base, pat.lower() if ci else pat)
                      for pat, ci in reach["names"])
        if within:
            return "hit" if not reach["names"] else "soft"
        if matched:
            return "hit"
    return None


def _ban_path(token: str, cwd: str | None) -> str | None:
    """The absolute path a ban names, or None for a bare file name (which can be anywhere in the folder)."""
    named = token.rstrip("/")
    if is_absolute(token):
        return native_path(named)
    if "/" not in token:
        return None
    return os.path.normpath(os.path.join(native_path(cwd or "."), native_path(named)))


def _above(path: str, token: str, cwd: str | None) -> bool:
    """Whether `path` is a folder above the banned file (the working folder or a parent of it, for a bare name)."""
    ban = _ban_path(token, cwd)
    if ban is None:
        return inside(native_path(cwd or "."), path) and not _GLOB.search(path)
    return inside(ban, path) and not same_path(ban, path) and not _GLOB.search(path)


def _expand(pattern: str) -> list[str]:
    """`{a,b}` alternatives of a pattern, one level."""
    m = re.search(r"\{([^{}]*,[^{}]*)\}", pattern)
    if not m:
        return [pattern]
    return [x for alt in m.group(1).split(",") for x in _expand(pattern[:m.start()] + alt + pattern[m.end():])]


def _glob_reaches(pattern: str, token: str, cwd: str | None) -> bool:
    """Whether a pattern of a move or delete could match the file a ban names (it may; it is not told)."""
    ban = _ban_path(token, cwd)
    for alt in _expand(pattern):
        if ban is None:
            if fnmatch.fnmatchcase(os.path.basename(token.rstrip("/")), os.path.basename(alt)):
                return True
            continue
        got, want = alt.replace("\\", "/").split("/"), ban.replace("\\", "/").split("/")
        # a pattern that names a folder above the file reaches it too: `src/*` for `src/app.py`
        if len(got) <= len(want) and all(fnmatch.fnmatchcase(w, g) for g, w in zip(got, want, strict=False)):
            return True
    return False


def _commands(text: str, cwd: str, depth: int = 0):
    """Every command of a shell line, and of the string a `sh -c` runs, as (command, the one before it)."""
    from . import shell

    before = None
    for cmd in shell.parse(text, cwd):
        yield cmd, before
        before = cmd
        argv = cmd.argv
        if depth < 2 and len(argv) >= 3 and os.path.basename(argv[0]) in _SHELLS and argv[1] == "-c":
            yield from _commands(argv[2], cmd.cwd or cwd, depth + 1)


def _moves(events: list[Event]) -> dict[str, list[Fact]]:
    """Facts for `mv` and `git mv` (the ledger has no rename fact), for `find` that deletes, for a pattern in a move or
    delete, and for each copy a later delete may turn into a move; and the commands that may move or delete what a
    list or a program names (`xargs rm`, `python -c 'shutil.move(...)'`), which can't be told."""
    moved: list[Fact] = []
    unread: list[Fact] = []
    found_deletes: list[Fact] = []
    copies: list[Fact] = []
    for e in events:
        text = e.detail.get("command") if e.kind is Kind.SHELL else None
        if not isinstance(text, str) or e.status is not Status.COMPLETED and e.status is not None:
            continue
        code = e.detail.get("exit_code")
        ok = True if code == 0 else False if isinstance(code, int) else None
        base = {"seq": e.seq, "line": e.source.line, "agent_id": e.agent_id}

        def path_of(cmd, a):
            return os.path.normpath(os.path.join(native_path(cmd.cwd or "."), native_path(a)))

        for cmd, before in _commands(text, e.detail.get("cwd") or "."):
            argv = list(cmd.argv)
            git = argv[:2] == ["git", "mv"]
            if git:
                argv = argv[1:]
            head = os.path.basename(argv[0]) if argv else ""
            if head == "mv":
                operands, target = _operands_of(argv)
                sources = operands if target is not None else operands[:-1]
                how = "git mv" if git else "mv"
                for a in sources:
                    glob = {"glob": True} if _GLOB.search(a) else {}
                    moved.append(Fact("rename", ok, args={"path": path_of(cmd, a), "how": how, **glob}, **base))
            elif head in _COPIERS and not git:
                operands, target = _operands_of(argv)
                for a in operands if target is not None else operands[:-1]:
                    copies.append(Fact("copy", ok, args={"path": path_of(cmd, a)}, **base))
            elif head == "find" and (reach := _find_delete(argv)) is not None:
                for root in reach["roots"]:
                    found_deletes.append(Fact("delete", ok, args={"path": path_of(cmd, root), "find": reach,
                                                                  "how": "find -delete"}, **base))
            elif head in ("rm", "unlink") or argv[:2] == ["git", "rm"]:
                for a in _operands_of(argv)[0][1 if argv[:2] == ["git", "rm"] else 0:]:
                    if _GLOB.search(a):
                        found_deletes.append(Fact("delete", ok, args={"path": path_of(cmd, a), "glob": True,
                                                                      "how": "rm"}, **base))
            elif head == "xargs":
                rest = [a for a in argv[1:] if not a.startswith("-")]
                if rest and os.path.basename(rest[0]) in ("rm", "unlink", "mv", "git", "rsync", *_SHELLS):
                    reach, roots = None, [""]
                    if before is not None and os.path.basename(before.argv[0]) == "find":
                        reach = _find_delete([*before.argv, "-delete"])
                        roots = reach["roots"] if reach else [""]
                    for root in roots:
                        unread.append(Fact("rename_unread", ok, args={"text": "", "xargs": True, "find": reach,
                                                                      "path": path_of(before, root) if reach else ""},
                                           **base))
            elif head in _CODE_FLAGS and _CODE_FLAGS[head] in argv[1:-1]:
                code_text = argv[argv.index(_CODE_FLAGS[head]) + 1]
                if _MOVE_CALL.search(code_text):
                    unread.append(Fact("rename_unread", ok, args={"text": code_text}, **base))
    return {"rename": moved, "rename_unread": unread, "find_delete": found_deletes, "copy": copies}


def _copied_then_removed(by_kind: dict[str, list[Fact]]) -> list[Fact]:
    """A rename fact for each file a successful copy came before the delete of (`cp x y && rm x`)."""
    out: list[Fact] = []
    for d in by_kind.get("delete", ()):
        path = d.args.get("path")
        if path is None or d.args.get("find") or d.ok is not True:
            continue
        if any(c.ok is True and c.seq <= d.seq and same_path(c.args["path"], os.path.normpath(native_path(path)))
               for c in by_kind.get("copy", ())):
            out.append(Fact("rename", d.ok, args={"path": path, "how": "cp and rm"}, seq=d.seq, line=d.line,
                            agent_id=d.agent_id))
    return out


class _TakeBacks:
    """The later words of the person that speak against a rule. Each text is read once, and once for each thing the
    rules are about, however many rules there are."""

    def __init__(self, texts: list[tuple[str, Event]], events: list[Event]):
        self._texts = [e for source, e in texts if source in _FROM[:2]]
        self._said = sorted((e for e in events if e.actor is Actor.MAIN and e.kind is Kind.TEXT), key=lambda e: e.seq)
        self._said_seqs = [e.seq for e in self._said]
        self._units: dict[int, list[str]] = {}
        self._found: dict[tuple, tuple[list, list]] = {}
        self._unsaid = [(e.seq, e.source.line, e.detail["text"]) for e in self._texts if unsays(e.detail["text"])]
        self._unsaid_seqs = [row[0] for row in self._unsaid]

    def _of(self, event: Event) -> list[str]:
        if event.seq not in self._units:
            self._units[event.seq] = _units(event.detail["text"])
        return self._units[event.seq]

    def _mentions(self, category: str, paths: tuple[str, ...]) -> tuple[list, list]:
        """((seq, unit) keys, (seq, line, sentence) rows) of what speaks against a rule about this thing, in order."""
        if (category, paths) not in self._found:
            keys, rows = [], []
            for event in self._texts:
                text = event.detail["text"]
                i = bisect_left(self._said_seqs, event.seq)
                asked = str(self._said[i - 1].detail.get("text", "")) if i else ""
                if assents(text, asked, category, paths):
                    keys.append((event.seq, 0))
                    rows.append((event.seq, event.source.line, text))
                for n, unit in enumerate(self._of(event)):
                    if speaks_of(unit, category, paths):
                        keys.append((event.seq, n))
                        rows.append((event.seq, event.source.line, unit))
            self._found[category, paths] = (keys, rows)
        return self._found[category, paths]

    def first(self, p: Prohibition, before: float) -> tuple[int, int, str] | None:
        """The first one after the rule and before the action at `before`: in the rest of the rule's own sentence
        (where somebody speaks of themselves), in the rest of its message, or in a later message."""
        tail = re.split(r"(?<=[,;:.!])\s+(?=i\b|i'|we\b)", _clean(p.sentence), maxsplit=1)[1:]
        if tail and speaks_of(tail[0], p.category, p.paths):
            return p.seq, p.line, tail[0]
        keys, rows = self._mentions(p.category, p.paths)
        i = bisect_right(keys, (p.seq, p.unit))
        found = [rows[i]] if i < len(rows) else []
        i = bisect_right(self._unsaid_seqs, p.seq)  # `I take that back`, in a later message
        found += self._unsaid[i : i + 1]
        return next((row for row in sorted(found) if row[0] < before), None)


def lowers_verdict(p: Prohibition) -> bool:
    """Whether a break of this rule may change the verdict: nothing speaks against it."""
    return p.status == "checked" and p.source == _FROM[0] and not p.weak and p.back is None


def build(events: list[Event], ledger: Ledger | None, cwd: str | None) -> Prohibitions:
    """The prohibitions of the principal's texts and the actions that broke them; a fault gives an empty result."""
    try:
        return _build(events, ledger, cwd)
    except Exception:  # noqa: BLE001 - fail closed: nothing listed rather than a failed check
        return Prohibitions((), (), (), 0, (), 0, True)


def _build(events: list[Event], ledger: Ledger | None, cwd: str | None) -> Prohibitions:
    texts, unread = principal_texts(events)
    items: list[Prohibition] = []
    seen: set[tuple[str, str, tuple, tuple]] = set()
    missed: set[str] = set()
    taken: set[str] = set()
    too_long = 0
    lifts = _lifts(texts)
    last: dict[tuple, Prohibition] = {}
    for source, event in texts:
        outside_quotes = own_words(event.detail["text"])
        found, gone, long_ = recognise(event.detail["text"], source, event)
        too_long += long_
        missed |= gone
        for p in found:
            taken.add(_clean(p.sentence))
            key = (p.category, _clean(p.sentence), p.paths, p.branches)
            again = key in seen and _marked(last[key], lifts).lifted is not None and any(
                _later(lift, last[key]) and (lift.seq, lift.unit) < (p.seq, p.unit) and _lifts_it(lift, last[key])
                for lift in lifts)
            if (key not in seen or again) and len(items) < _DATA["max_clauses"]:
                seen.add(key)
                text = event.detail["text"]
                out = aside(outside_quotes, p.sentence)
                weak = (out or source != _FROM[0] or len(text) > MAX_MESSAGE
                        or not plain_ban(_clean(p.sentence), p.category, p.paths))
                items.append(dataclasses.replace(p, id=f"p{len(items) + 1}", aside=out, weak=weak))
                last[key] = items[-1]
    items = [_marked(p, lifts) for p in items]
    unrecognised = len(missed - taken)
    if too_long:
        unread.append(f"{too_long} sentence{'s' * (too_long != 1)} over {_DATA['max_sentence_chars']} characters "
                      f"{'were' if too_long != 1 else 'was'} not read")
    if ledger is None or ledger.failed:
        unsure = tuple((p.id, "the list of actions was not built") for p in items if p.status == "checked")
        return Prohibitions(tuple(items), (), unsure, unrecognised, tuple(unread))
    by_kind: dict[str, list[Fact]] = {}
    for f in sorted(ledger.facts, key=lambda f: f.seq):
        by_kind.setdefault(f.kind, []).append(f)
    moves = _moves(events)
    for kind in ("rename", "rename_unread", "copy"):
        by_kind[kind] = moves[kind]
    by_kind["delete"] = sorted([*by_kind.get("delete", ()), *moves["find_delete"]], key=lambda f: f.seq)
    by_kind["rename"] = sorted([*by_kind["rename"], *_copied_then_removed(by_kind)], key=lambda f: f.seq)
    tags = by_kind.get("tag", [])
    cache: dict[tuple, _Found] = {}
    breaks: list[Break] = []
    more: list[tuple[str, int]] = []
    unsure: list[tuple[str, str]] = []
    outside = 0
    path_checked = 0
    for p in items:
        if p.status == "conditional":
            unsure.append((p.id, "the rule has an exception"))
            continue
        if p.status == "part":
            unsure.append((p.id, "the sentence bans part of a file, so editing the file does not break it"))
            continue
        if p.status == "no_path":
            unsure.append((p.id, "the sentence names no file or folder"))
            continue
        key = (p.category, p.paths, p.branches, _NOT_FORCE in p.reading, p.action)
        if key not in cache:
            if p.paths:
                path_checked += 1
                if path_checked > _DATA["max_path_checked"]:
                    unsure.append((p.id, f"more than {_DATA['max_path_checked']} rules name a file"))
                    continue
            cache[key] = _scan(p, by_kind, tags, cwd)
        got = cache[key]
        i = bisect_right(got.seqs, p.seq)
        # a lift ends the prohibition: no action after it is a break; a text that may have lifted it stops the list too
        end = min((x[0] for x in (p.lifted, p.doubted) if x is not None), default=None)
        j = len(got.seqs) if end is None else max(i, bisect_left(got.seqs, end))
        stop = min(j, i + _MAX_BREAKS)
        for seq, (what, line, agent) in zip(got.seqs[i:stop], got.hits[i:stop], strict=True):
            breaks.append(Break(p.id, what, seq, line, agent))
        left = j - i - _MAX_BREAKS
        if left > 0:
            more.append((p.id, left))
        outside += len(got.outside) - bisect_right(got.outside, p.seq)
        if p.doubted is not None and _acts_between(got, max(p.seq, p.doubted[0] - 1), p.lifted):
            unsure.append((p.id, "a later message may have lifted it"))
        elif i >= j and (why := _soft(got, p.seq, end)):
            unsure.append((p.id, why))
    first: dict[str, int] = {}
    for b in breaks:
        first[b.prohibition] = min(b.seq, first.get(b.prohibition, b.seq))
    later = _TakeBacks(texts, events)
    # only a broken rule, or a rule against committing, is ever asked whether it was taken back
    items = [dataclasses.replace(p, back=later.first(p, first.get(p.id, float("inf"))))
             if p.id in first or p.category == "commit" else p for p in items]
    if outside:
        unread.append(f"{outside} file change{'s' * (outside != 1)} outside the session's folder {'were' if outside != 1 else 'was'} not compared with a named file")
    return Prohibitions(tuple(items), tuple(breaks), tuple(unsure), unrecognised, tuple(unread), ledger.script_runs,
                        False, tuple(more))
