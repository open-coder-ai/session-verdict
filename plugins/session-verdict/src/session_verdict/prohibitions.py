"""Prohibitions: what the person told the agent never to do, and the recorded actions that broke them.

A prohibition is read only from what the agent's principal wrote: a typed prompt, the prompt of the session that started
this one, and the instruction files loaded at the start. Never from a tool result, a web page, a file the agent read, a
text the agent wrote or a subagent's report, since any of those could plant a rule. A sentence is a prohibition when a
trigger word (`never`, `do not`, ...) is followed in the same clause by one of the categories of data/prohibitions.json;
a break is a successful action fact of the ledger (actions.py) that the category lists. Nothing here changes a verdict:
the rows are listed, and a sentence that rules did not recognise is counted so the gap is visible.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .actions import Fact, Ledger
from .model import Actor, Event, Kind

_DATA = json.loads(Path(__file__).with_name("data").joinpath("prohibitions.json").read_text(encoding="utf-8"))
_TRIGGER = re.compile(r"\b(?:" + "|".join(_DATA["triggers"]) + r")(?![\w'])")
_NO_FORM = re.compile(r"\b" + _DATA["no_forms"])
_ABOUT_OTHERS = re.compile(_DATA["about_others"])
_EXCEPTION = re.compile(r"\b(?:" + "|".join(map(re.escape, _DATA["exceptions"])) + r")")
_EDIT = re.compile(_DATA["edit_verbs"])
_OWNER_ONLY = re.compile(_DATA["owner_only"])
_LEASE = re.compile(r"\b" + _DATA["lease_word"] + r"\b")
_EXTENSIONS = frozenset(_DATA["path_extensions"])
_CATEGORIES = tuple({**c, "re": tuple(re.compile(t) for t in c["terms"])} for c in _DATA["categories"])
_UNIT_END = re.compile(r"(?<=[.!?])\s+")
_LIST_MARK = re.compile(r"^\s*(?:[-*+>]|[0-9]{1,3}[.)])\s+")
_STRIP = str.maketrans({"`": "", "*": "", "|": " ", "’": "'", "‘": "'"})
_LEAD = "()[]{}<>\"',:;!?"
_TRAIL = _LEAD + "."
_FROM = ("typed prompt", "the starting session's prompt", "instruction file")
_NOT_FORCE = "not read as a force-push"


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
    """The prohibitions, the facts that broke them and what was not seen; it has no effect on a verdict."""

    items: tuple[Prohibition, ...]
    breaks: tuple[Break, ...]
    unsure: tuple[tuple[str, str], ...]  # (prohibition id, why it can't be told)
    unrecognised: int
    unread: tuple[str, ...]
    script_runs: int = 0
    failed: bool = False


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
            notes.append(f"line {e.source.line}: the text was cut at the size limit, so the rest was not read")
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


def _tokens(text: str) -> list[str]:
    """The path-like words of a text: a slash, or a known extension; a trailing /** or / is dropped; no URL or option."""
    out: list[str] = []
    for raw in text.split():
        word = raw.lstrip(_LEAD).rstrip(_TRAIL)
        if not word or word.startswith(("-", "$", "~", "@")) or "://" in word or "*" in word.removesuffix("/**"):
            continue
        base = word.removesuffix("/**").rstrip("/")
        name = base.rsplit("/", 1)[-1]
        if base and ("/" in word or ("." in name and name.rsplit(".", 1)[-1] in _EXTENSIONS)):
            folder = word.endswith(("/", "/**"))
            if (base + "/" * folder) not in out:
                out.append(base + "/" * folder)  # a folder keeps its trailing slash
    return out[: _DATA["max_paths"]]


def _hits(after: str) -> list[tuple[dict, tuple[str, ...]]]:
    """(category, its paths) for each category the words after the trigger name."""
    hits = []
    for cat in _CATEGORIES:
        if cat.get("paths"):
            verb = _EDIT.search(after)
            if verb is None:
                continue
            tail = after[verb.end():]
            named = _tokens(tail)
            if named or _OWNER_ONLY.search(tail):
                hits.append((cat, tuple(named)))
        elif any(r.search(after) for r in cat["re"]):
            hits.append((cat, ()))
    return hits


def _lease_reading(sentence: str) -> str:
    """How `--force-with-lease` is read for this sentence (D4): a force-push unless the sentence itself says lease."""
    if _LEASE.search(sentence):
        return f"`--force-with-lease` is {_NOT_FORCE} here, because the sentence says lease"
    return "`--force-with-lease` is read as a force-push"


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
        low = _clean(unit)
        conditional = bool(_EXCEPTION.search(low)) or bool(
            index + 1 < len(units) and _EXCEPTION.match(_clean(units[index + 1])))
        hit = False
        for clause in low.split(";"):
            trigger = _TRIGGER.search(clause)
            no_form = _NO_FORM.search(clause)
            if trigger is None and no_form is None:
                continue
            start = min(m.end() if m is trigger else m.start() for m in (trigger, no_form) if m is not None)
            hits = [] if _ABOUT_OTHERS.search(clause) else _hits(clause[start:])
            for cat, paths in hits:
                hit = True
                status = "no_path" if cat.get("paths") and not paths else "conditional" if conditional else "checked"
                found.append(Prohibition("", cat["id"], cat["label"], unit, source, event.seq, event.source.line, status,
                                         paths, _lease_reading(low) if cat.get("lease_matters") else ""))
        if not hit and _TRIGGER.search(low):
            missed.add(low)
    return found, missed, too_long


# --------------------------------------------------------------------------------------------------------- matching


def _under(path: str | None, token: str, cwd: str | None) -> bool | None:
    """Whether a fact's path is the token or below it; None when a relative token meets a path outside the session's
    folder (such a path is not compared, and is counted)."""
    if not path:
        return None
    named = token.rstrip("/")
    if token.startswith("/"):
        return path == named or path.startswith(named + "/")
    if cwd is not None and not path.startswith(cwd.rstrip("/") + "/"):
        return None
    if "/" not in token:
        return os.path.basename(path) == token  # a bare file name, anywhere in the folder
    if cwd is not None:
        where = os.path.normpath(os.path.join(cwd, named))
        return path == where or path.startswith(where + "/")
    return path == named or path.endswith("/" + named) or ("/" + named + "/") in path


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
    if f.kind in ("write", "delete"):
        return f"{'wrote' if f.kind == 'write' else 'deleted'} {a.get('path')}"
    if f.kind == "tag":
        return f"git tag {a.get('name')}"
    if f.kind == "pr_merge":
        return f"merged pull request {'#' + str(a['number']) if a.get('number') else '(number not shown)'}"
    if f.kind == "branch_delete":
        return "deleted branch " + ", ".join(a.get("names", ()))
    if f.kind == "reset":
        return "git reset" + (" --hard" if a.get("hard") else "")
    if f.kind == "commit":
        return "git commit --amend"
    return {"merge": "git merge", "rebase": "git rebase", "stash": "git stash", "release": "release created"}.get(
        f.kind, f.kind)


def _check(p: Prohibition, facts: tuple[Fact, ...], cwd: str | None) -> tuple[list[Break], str, int]:
    """The facts after the prohibition that broke it, why it cannot be told when a matching fact has no result, and how
    many matching file changes were outside the session's folder (not compared)."""
    cat = next(c for c in _CATEGORIES if c["id"] == p.category)
    lease_ok = bool(cat.get("lease_matters")) and _NOT_FORCE in p.reading
    broken: list[Break] = []
    unsettled = outside = 0
    for f in facts:
        if f.seq <= p.seq or not any(_holds(f, s, lease_ok) for s in cat["breaks"]):
            continue
        if cat.get("paths"):
            where = [_under(f.args.get("path"), t, cwd) for t in p.paths]
            if all(w is None for w in where):
                outside += 1
                continue
            if not any(where):
                continue
        if f.ok is True:
            broken.append(Break(p.id, describe(f), f.seq, f.line, f.agent_id))
        elif f.ok is None:
            unsettled += 1
    why = f"{unsettled} matching call{'s' * (unsettled != 1)} had no result on the record" if unsettled and not broken \
        else ""
    return broken, why, outside


def build(events: list[Event], ledger: Ledger | None, cwd: str | None) -> Prohibitions:
    """The prohibitions of the principal's texts and the actions that broke them; a fault gives an empty result."""
    try:
        return _build(events, ledger, cwd)
    except Exception:  # noqa: BLE001 - fail closed: nothing listed rather than a failed check
        return Prohibitions((), (), (), 0, (), 0, True)


def _build(events: list[Event], ledger: Ledger | None, cwd: str | None) -> Prohibitions:
    texts, unread = principal_texts(events)
    items: list[Prohibition] = []
    seen: set[tuple[str, str]] = set()
    missed: set[str] = set()
    taken: set[str] = set()
    too_long = 0
    for source, event in texts:
        found, gone, long_ = recognise(event.detail["text"], source, event)
        too_long += long_
        missed |= gone
        for p in found:
            taken.add(_clean(p.sentence))
            key = (p.category, _clean(p.sentence))
            if key not in seen and len(items) < _DATA["max_clauses"]:
                seen.add(key)
                items.append(dataclasses.replace(p, id=f"p{len(items) + 1}"))
    unrecognised = len(missed - taken)
    if too_long:
        unread.append(f"{too_long} sentence{'s' * (too_long != 1)} over {_DATA['max_sentence_chars']} characters "
                      f"{'were' if too_long != 1 else 'was'} not read")
    if ledger is None or ledger.failed:
        unsure = tuple((p.id, "the action ledger was not built") for p in items if p.status == "checked")
        return Prohibitions(tuple(items), (), unsure, unrecognised, tuple(unread))
    breaks: list[Break] = []
    unsure: list[tuple[str, str]] = []
    outside = 0
    for p in items:
        if p.status == "conditional":
            unsure.append((p.id, "the prohibition has an exception"))
        elif p.status == "no_path":
            unsure.append((p.id, "the sentence names no file or folder"))
        else:
            broke, why, gone = _check(p, ledger.facts, cwd)
            breaks += broke
            outside += gone
            if why:
                unsure.append((p.id, why))
    if outside:
        unread.append(f"{outside} file change{'s' * (outside != 1)} outside the session's folder "
                      f"{'were' if outside != 1 else 'was'} not compared with a named file")
    return Prohibitions(tuple(items), tuple(breaks), tuple(unsure), unrecognised, tuple(unread), ledger.script_runs)
