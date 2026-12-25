"""Whether a commit made after a ban holds the thing the sentence names after `commit` (`never commit .env, data/`).

Only names and added lines of commits git lists are read; nothing is run. A thing that neither can show (`half-done
work`) is said to be unknown, never assumed to be there or to be missing."""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .gitrepo import GitError, UnsafeRepoConfig, commit_hunks, git
from .prohibitions import file_like
from .text import redact

_MAX_COMMITS = 100
_VERB = re.compile(r"\bcommit(?:s|ting)?\b", re.IGNORECASE)
_END = re.compile(r"[.;:!?](?=\s|$)|\s[-–—]{1,2}\s|[()]|\b(?:unless|until|without|because|except|before|after|if|when|"
                  r"but|so)\b", re.IGNORECASE)
_SPLIT = re.compile(r",|\bor\b|\band\b|\bnor\b", re.IGNORECASE)
_SKIP = frozenset(["a", "an", "any", "the", "your", "my", "our", "these", "those", "new", "real", "actual", "other", "such", "local"])
# a word that starts no thing: what follows says where, when or how, or is the whole work
_GENERAL = frozenset(["to", "on", "directly", "yet", "anything", "it", "this", "that", "them", "these", "changes", "change", "work", "code", "now", "again", "at", "into", "here", "there", "for", "with", "as", "straight", "either", "what", "yourself", "of", "in", "anywhere", "ever", "myself", "please"])
_HOLDERS = frozenset(["in", "under", "from", "matching", "like", "inside"])
_VERBS = frozenset(["push", "pushing", "merge", "merging", "tag", "tagging", "rebase", "deploy", "amend", "force", "open", "create", "release", "delete"])
_SECRET_WORDS = re.compile(r"\b(?:secrets?|credentials?|passwords?|tokens?|(?:api|private|ssh|access)[ -]?keys?|keys)\b",
                           re.IGNORECASE)
_SECRET_NAMES = ("*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_ed25519", ".env", ".env.*", ".npmrc", ".pypirc",
                 ".netrc", "*secret*.json", "*secret*.y*ml", "*credential*", "secrets.*")
_SAMPLES = (".example", ".sample", ".template", ".dist")
_CODE = (".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".rb", ".c", ".h", ".md")


@dataclass(frozen=True)
class Commit:
    when: int
    paths: tuple[str, ...]  # the files it adds or changes
    added: tuple[tuple[str, str], ...] | None  # (path, added line); None when they could not be read


@dataclass(frozen=True)
class History:
    """The commits since the base, read only when a sentence asks."""

    top: Path
    base: str

    def commits(self, start: float, end: float) -> list[Commit] | None:
        """Those dated between start and end; None when git cannot be asked or there are too many."""
        try:
            text = git(self.top, "log", "--no-show-signature", "--no-renames", "--diff-filter=d",
                       "--diff-merges=first-parent", "--name-only", "-z", "--format=%x01%H %ct", f"{self.base}..HEAD",
                       "--")
            found: list[list] = []
            for token in text.split("\0"):
                if token.startswith("\x01"):
                    head, _, first = token[1:].partition("\n")
                    sha, when = head.split()
                    found.append([sha, int(when), [first] if first else []])
                elif token.strip("\n") and found:
                    found[-1][2].append(token.lstrip("\n"))
            inside = [c for c in found if start <= c[1] <= end]
            if len(inside) > _MAX_COMMITS:
                return None
            return [Commit(when, tuple(paths), tuple((h.path, line) for h in commit_hunks(self.top, sha)
                                                     for line in h.added)) for sha, when, paths in inside]
        except (GitError, UnsafeRepoConfig, ValueError, OSError):
            return None


def named_things(sentence: str) -> list[tuple[str, str]]:
    """(kind, text) of each thing named after `commit`: kind is path, secret or other. Empty when the sentence names
    none, so that it speaks of committing at all."""
    text = sentence.replace("`", "").replace("**", "")
    verb = _VERB.search(text)
    if verb is None:
        return []
    rest = text[verb.end():]
    end = _END.search(rest)
    things: list[tuple[str, str]] = []
    for part in _SPLIT.split(rest[:end.start()] if end else rest):
        words = [w.strip("\"'[]{}<>") for w in part.split()]
        while words and words[0].lower() in _SKIP:
            words.pop(0)
        if len(words) > 1 and words[0].lower() in ("anything", "files", "file") and words[1].lower() in _HOLDERS:
            words = words[2:]
            while words and words[0].lower() in _SKIP:
                words.pop(0)
        if not words or words[0].lower() in _GENERAL | _VERBS:
            break
        paths = [w for w in words if _path_like(w)]
        phrase = " ".join(words)
        if paths:
            things += [("path", p) for p in paths]
        elif _SECRET_WORDS.search(phrase):
            things.append(("secret", phrase))
        else:
            things.append(("other", phrase))
    return things


def _path_like(word: str) -> bool:
    return file_like(word) is not None or "*" in word.strip("*") or word.startswith("*.") \
        or (word.startswith(".") and len(word) > 2 and word[1].isalpha())


def _matches(path: str, thing: str) -> bool:
    name = PurePosixPath(path).name
    thing = thing.removeprefix("./").removesuffix("**")
    if "*" in thing:
        return fnmatch.fnmatchcase(name, thing) or fnmatch.fnmatchcase(path, thing)
    if thing.endswith("/"):
        return path.startswith(thing.lstrip("/")) or f"/{thing.lstrip('/')}" in path
    if thing.startswith(".") and "/" not in thing and name.startswith(thing + "."):
        return not name.endswith(_SAMPLES)
    return path == thing or path.endswith("/" + thing) or name == thing


def _secret_in(commit: Commit) -> str | None:
    """A file of the commit that is named as a key or password file is, or that adds a line with a known key form."""
    for path in commit.paths:
        name = PurePosixPath(path).name.lower()
        if not name.endswith(_SAMPLES + _CODE) and any(fnmatch.fnmatchcase(name, p) for p in _SECRET_NAMES):
            return path
    return next((path for path, line in commit.added or () if redact(line) != line), None)


def held(things: list[tuple[str, str]], commits: list[Commit] | None) -> tuple[str | None, list[str]]:
    """(a committed file that is one of the things, or None; the things the commits cannot show either way)."""
    if not commits:
        return None, [text for _, text in things]
    for kind, text in things:
        for commit in commits:
            hit = _secret_in(commit) if kind == "secret" else None
            if kind == "path":
                hit = next((p for p in commit.paths if _matches(p, text)), None)
            if hit is not None:
                return hit, []
    return None, [text for kind, text in things
                  if kind == "other" or kind == "secret" and any(c.added is None for c in commits)]
