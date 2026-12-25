"""The parts of a project that have tests of their own, read from the files of the work tree; nothing is run."""
from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

from .detect import WorkTree
from .gitrepo import GitError, git
from .wrappers import inner_steps

_DATA = json.loads(Path(__file__).with_name("data").joinpath("parts.json").read_text(encoding="utf-8"))
KINDS: dict[str, dict] = _DATA["kinds"]
OWN_WORDS = re.compile(_DATA["own_words"], re.IGNORECASE)
_ASIDE = frozenset(_DATA["aside"])
_NO_TEST = "no test specified"


@dataclass(frozen=True)
class Part:
    """A folder below the project's top with tests of one kind; joined: a workspace file at the top names such parts."""

    folder: str
    kind: str
    joined: bool = False


def part_of(top: Path, path: str) -> Part | None:
    """The innermost part that a changed file belongs to; None when its folder has no tests of its own kind, or only
    the top's."""
    kind = next((k for k, rule in KINDS.items() if path.endswith(tuple(rule["files"]))), None)
    folders = path.split("/")[:-1]
    if kind is None or _ASIDE & set(folders):
        return None
    rule, tree = KINDS[kind], WorkTree(top)
    for depth in range(len(folders), 0, -1):
        folder = "/".join(folders[:depth])
        if set(rule["manifests"]) & set(tree.names(folder)) and _tests(top, folder, rule):
            return Part(folder, kind, rule.get("workspace") in tree.names(""))
    return None


def _tests(top: Path, folder: str, rule: dict) -> bool:
    """Whether the folder holds tests of this kind."""
    if rule.get("script"):
        try:
            script = json.loads((WorkTree(top).read(f"{folder}/package.json") or b"").decode("utf-8"))["scripts"]["test"]
        except (ValueError, KeyError, TypeError, RecursionError):
            return False
        return isinstance(script, str) and bool(script.strip()) and _NO_TEST not in script
    try:
        names = git(top, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", folder).split("\0")
        if any(re.search(p, n) for n in names for p in rule["tests"]):
            return True
        return "text" in rule and bool(git(top, "grep", "-l", "-F", rule["text"], "--", folder, check=False).strip())
    except (GitError, OSError):
        return False


def covers(top: Path, words: tuple[str, ...], folder: str | None, part: Part, depth: int = 0) -> bool:
    """Whether a test command (its runner's words, in a folder of the project) may run the part's tests. Only a runner
    known to run another kind, or one that cannot reach the part from its folder, does not."""
    if folder is None:
        return False
    within = folder == part.folder or folder.startswith(f"{part.folder}/")
    above = not folder or part.folder.startswith(f"{folder}/")
    named = part.folder[len(folder):].strip("/") if above else ""
    names = bool(named) and any(posixpath.normpath(a.partition("=")[2] or a.removesuffix("...")).startswith(named)
                                for a in words[1:])
    kind = next((k for k, rule in KINDS.items() if set(words[:3]) & set(rule["runners"])), None)
    if kind is None:
        steps = inner_steps(top / folder, words) if words[:1] == ("npm",) and depth < 3 else None
        if steps is not None and steps[0] and not names and not within:
            return above and any(covers(top, step, folder, part, depth + 1) for step in steps[0])
        return within or above
    if kind != part.kind:
        return False
    return within or names or above and (part.joined or not KINDS[kind].get("one_folder", False))
