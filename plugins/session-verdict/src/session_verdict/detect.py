"""Zero-configuration re-runs: the commands come from the repo's own files, by fixed rules, never from the transcript.

The rules are data (data/detect.json) and give fixed argument lists, never a shell string. The files are read at the
base commit when a base is known and trusted, else from the working tree, and the report says which.
"""
from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path
from typing import Protocol

from .gitrepo import list_dirs, list_tree, show_file
from .records import read_repo_file
from .setting import Step

_DATA = json.loads(Path(__file__).with_name("data").joinpath("detect.json").read_text(encoding="utf-8"))
WORDS: dict[str, str] = _DATA["words"]
_MAX = _DATA["max_file_bytes"]


class Tree(Protocol):
    """Where the detection inputs are read from: the plain files in a folder, and the bytes of one file."""

    def names(self, folder: str) -> list[str]:
        """Names of the regular files directly in folder ("" is the top)."""

    def read(self, path: str) -> bytes | None:
        """The bytes of a regular file, or None."""

    def dirs(self, folder: str) -> list[str]:
        """Names of the folders directly in folder ("" is the top)."""


class BaseTree:
    """The files as they were at one commit, read through git (never the working tree)."""

    def __init__(self, repo: Path, commit: str):
        """Name the repo and the commit."""
        self.repo, self.commit = repo, commit

    def names(self, folder: str) -> list[str]:
        """Plain files directly in folder at the commit."""
        return sorted(list_tree(self.repo, self.commit, folder) or ())

    def read(self, path: str) -> bytes | None:
        """The file's bytes at the commit, cut off past the size limit."""
        data = show_file(self.repo, self.commit, path)
        return None if data is None or len(data) > _MAX else data

    def dirs(self, folder: str) -> list[str]:
        """Folders directly in folder at the commit."""
        return list_dirs(self.repo, self.commit, folder)


class WorkTree:
    """The files in the working tree, which is what the re-run's copy holds; links are never followed."""

    def __init__(self, top: Path):
        """Name the top folder."""
        self.top = top

    def names(self, folder: str) -> list[str]:
        """Plain files directly in folder, links left out."""
        try:
            with os.scandir(self.top / folder if folder else self.top) as entries:
                return sorted(e.name for e in entries if e.is_file(follow_symlinks=False))
        except OSError:
            return []

    def read(self, path: str) -> bytes | None:
        """The file's bytes when it is a regular file within the size limit."""
        return read_repo_file(self.top / path, _MAX)

    def dirs(self, folder: str) -> list[str]:
        """Plain folders directly in folder, links left out."""
        try:
            with os.scandir(self.top / folder if folder else self.top) as entries:
                return sorted(e.name for e in entries if e.is_dir(follow_symlinks=False))
        except OSError:
            return []


class _Below:
    """A tree seen from one folder below its top: the same detection rules read the files of a sub-project."""

    def __init__(self, tree: Tree, folder: str):
        """Name the tree and the folder that becomes its top."""
        self.tree, self.folder = tree, folder

    def names(self, folder: str) -> list[str]:
        """Plain files directly in folder, below the sub-project's top."""
        return self.tree.names(f"{self.folder}/{folder}" if folder else self.folder)

    def read(self, path: str) -> bytes | None:
        """The bytes of a file below the sub-project's top."""
        return self.tree.read(f"{self.folder}/{path}")


def _json_value(tree: Tree, spec: dict):
    """The string the key path holds in a JSON file, or None when the file, the key or a string value is not there."""
    raw = tree.read(spec["file"])
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    for key in spec["path"]:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, str) and data.strip() else None


def _matches(tree: Tree, rule: dict) -> bool:
    """Whether the repo's files signal this rule's runner."""
    top = tree.names("")
    if any(name in top for name in rule.get("files_any", ())):
        return True
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in rule.get("top_globs_any", ()) for name in top):
        return True
    for folder, pattern in rule.get("globs_any", ()):
        if any(fnmatch.fnmatchcase(name, pattern) for name in tree.names(folder)):
            return True
    spec = rule.get("json_key")
    if spec is None:
        return False
    value = _json_value(tree, spec)
    return value is not None and value.strip() not in spec["not_a_test"]


def detect(tree: Tree) -> tuple[Step, ...]:
    """The steps the repo's own files call for, in the data's order. With none at the top of the repo, the folders
    directly under it are looked at the same way (a project in `backend/`); empty when none is recognised."""
    steps = tuple(Step(rule["name"], tuple(rule["argv"]), rule["timeout"]) for rule in _DATA["rules"]
                  if _matches(tree, rule))
    return steps or _below(tree)


def _below(tree: Tree) -> tuple[Step, ...]:
    """The steps found in the folders directly under the top, at most `max` of them; hidden folders, one that starts
    with `-` (it would read as an option) and the names the data skips are not looked at."""
    rule = _DATA["folders"]
    steps: list[Step] = []
    folders = [f for f in tree.dirs("") if not f.startswith((".", "-")) and f not in rule["skip"]]
    for folder in folders:
        if len(steps) >= rule["max"]:
            break
        below = _Below(tree, folder)
        steps += [Step(f'{r["name"]} ({folder})', tuple(r["argv"]), r["timeout"], folder)
                  for r in _DATA["rules"] if _matches(below, r)]
    return tuple(steps[: rule["max"]])


def default_ignored(path: str) -> bool:
    """Whether a repo-relative path is build output a toolchain writes (`__pycache__/`, `*.pyc`, `node_modules/`,
    `target/`, `.DS_Store`): not work, wherever the repo's .gitignore stands."""
    rule = _DATA["default_ignored"]
    *folders, name = path.split("/")
    return any(f in rule["folders"] for f in folders) or any(fnmatch.fnmatchcase(name, p) for p in rule["files"])


def config_changed(steps, paths) -> tuple[str, ...]:
    """The changed paths that are runner-config files of the detectors behind these steps (by file name, in any
    folder), in the order given."""
    names = {step.name.split(" (")[0] for step in steps}
    patterns = [p for rule in _DATA["rules"] if rule["name"] in names for p in rule["config_files"]]
    return tuple(dict.fromkeys(path for path in paths
                               if any(fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pat) for pat in patterns)))
