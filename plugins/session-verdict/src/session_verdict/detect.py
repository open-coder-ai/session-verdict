"""Zero-configuration re-runs: the commands come from the repo's own files, by fixed rules, never from the transcript.

The rules are data (data/detect.json) and give fixed argument lists, never a shell string. The files are read at the
base commit when a base is known and trusted, else from the working tree, and the report says which.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Protocol

from .gitrepo import list_dirs, list_tree, show_file
from .records import read_repo_file
from .setting import Step

_DATA = json.loads(Path(__file__).with_name("data").joinpath("detect.json").read_text(encoding="utf-8"))
WORDS: dict[str, str] = _DATA["words"]
_MAX = _DATA["max_file_bytes"]
_UT = _DATA["unittest"]
_UT_USES, _UT_NOT_WITH = re.compile(_UT["uses"]), re.compile(_UT["not_with"], re.MULTILINE)
_UT_FOLDER = re.compile(_UT["folder_name"])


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

    def dirs(self, folder: str) -> list[str]:
        """Folders directly in folder, below the sub-project's top."""
        return self.tree.dirs(f"{self.folder}/{folder}" if folder else self.folder)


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


_NESTED_FOLDERS = 10  # at most this many folders are looked at for one nested pattern


def _folders(tree: Tree, pattern: str) -> list[str]:
    """The folders a pattern such as `tests/*` or `src/*/tests` names: `*` is any one visible folder."""
    found = [""]
    for part in pattern.split("/"):
        if part == "*":
            found = [f"{f}/{d}".lstrip("/") for f in found for d in tree.dirs(f)
                     if not d.startswith((".", "-")) and d != "__pycache__" and _UT_FOLDER.fullmatch(d)]
        else:
            found = [f"{f}/{part}".lstrip("/") for f in found]
        found = found[:_NESTED_FOLDERS]
    return found


def _nested(tree: Tree, rule: dict) -> bool:
    """Whether a Python packaging signal at the top and test files in a nested folder (`tests/unit/`, a package's own
    `tests/`) signal the pytest rule where no pytest configuration file does."""
    top = tree.names("")
    if not any(fnmatch.fnmatchcase(name, pattern) for name in top for pattern in rule.get("python_signals", ())):
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for template in rule.get("nested", ())
               for folder in _folders(tree, template) for name in tree.names(folder)
               for pattern in rule["nested_files"])


def _matches(tree: Tree, rule: dict) -> bool:
    """Whether the repo's files signal this rule's runner."""
    top = tree.names("")
    if any(name in top for name in rule.get("files_any", ())):
        return True
    if "nested" in rule and _nested(tree, rule):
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
    steps = tuple(Step(name, argv, timeout) for name, argv, timeout in _steps(tree))
    return steps or _below(tree)


def _steps(tree: Tree) -> list[tuple[str, tuple[str, ...], int]]:
    """(name, argv, timeout) of each runner the files of this tree signal. A repo whose tests use only unittest and
    that has no pytest configuration runs unittest in place of the pytest rule's guess."""
    found = [(r["name"], tuple(r["argv"]), r["timeout"]) for r in _DATA["rules"] if _matches(tree, r)]
    unittest = _unittest(tree)
    if not unittest:
        return found
    return unittest + [step for step in found if step[0] != "pytest"]


def _pytest_configured(tree: Tree) -> bool:
    """Whether the repo configures pytest: a pytest.ini or conftest.py (at the top or in a tests folder), or a
    packaging or tox file that names pytest."""
    folders = ("", *_UT["folders"])
    if any(name in tree.names(folder) for folder in folders for name in _UT["pytest_files"]):
        return True
    for name in _UT["pytest_mentions"]:
        raw = tree.read(name)
        if raw is not None and b"pytest" in raw:
            return True
    return False


def _unittest_folders(tree: Tree) -> list[tuple[str, bool]]:
    """The folders that directly hold test files, as (path, whether it and every folder above it is a package): a
    tests folder itself and one level of folders below it, at most `max` of them."""
    found: list[tuple[str, bool]] = []
    for top in _UT["folders"]:
        names = tree.names(top)
        package = "__init__.py" in names
        if any(fnmatch.fnmatchcase(n, _UT["files"]) for n in names):
            found.append((top, package))
        for sub in tree.dirs(top):
            if sub == "__pycache__" or not _UT_FOLDER.fullmatch(sub):
                continue
            inside = tree.names(f"{top}/{sub}")
            if any(fnmatch.fnmatchcase(n, _UT["files"]) for n in inside):
                found.append((f"{top}/{sub}", package and "__init__.py" in inside))
    return found[: _DATA["folders"]["max"]]


def _unittest_only(tree: Tree, folders: list[str]) -> bool:
    """Whether every test file in these folders is a unittest file: some define a TestCase, none mention pytest or
    define a bare test function. A file that cannot be read is left out of the question."""
    uses = False
    count = 0
    for folder in folders:
        for name in tree.names(folder):
            if not fnmatch.fnmatchcase(name, _UT["files"]):
                continue
            count += 1
            if count > _UT["max_test_files"]:
                return False
            raw = tree.read(f"{folder}/{name}")
            if raw is None:
                continue
            text = raw.decode("utf-8", errors="replace")
            if _UT_NOT_WITH.search(text):
                return False
            uses = uses or _UT_USES.search(text) is not None
    return uses


def _unittest(tree: Tree) -> list[tuple[str, tuple[str, ...], int]]:
    """The unittest runs for a repo whose tests are unittest-only with no pytest configuration: one `discover` for the
    tests folder when every folder that holds tests is a package, else one per folder that holds test files (unittest
    finds nothing below a folder that is not a package). Empty when it does not apply."""
    folders = _unittest_folders(tree)
    if not folders or _pytest_configured(tree) or not _unittest_only(tree, [f for f, _ in folders]):
        return []
    roots = {f.split("/")[0] for f, _ in folders}
    if len(folders) > 1 and len(roots) == 1 and all(package for _, package in folders):
        folders = [(roots.pop(), True)]
    name, argv = _UT["name"], tuple(_UT["argv"])
    return [(name if len(folders) == 1 else f"{name} ({folder})",
             (*argv, folder, *(_UT["package_top"] if package else ())), _UT["timeout"]) for folder, package in folders]


def _below(tree: Tree) -> tuple[Step, ...]:
    """The steps found in the folders directly under the top, at most `max` of them, else in the packages two folders
    down (`packages/a`); hidden folders, one that starts with `-` (it would read as an option) and the names the data
    skips are not looked at."""
    rule = _DATA["folders"]

    def looked_at(folder: str) -> list[str]:
        return [f for f in tree.dirs(folder) if not f.startswith((".", "-")) and f not in rule["skip"]]

    steps = _in(tree, looked_at(""), rule["max"])
    if steps:
        return steps[: rule["max"]]
    # two folders down only under a folder that holds packages, and only when every one found fits: running some of
    # a project's packages would vouch for none of the rest
    deeper = [f"{c}/{f}" for c in looked_at("") if c in rule["containers"] for f in looked_at(c)]
    steps = _in(tree, deeper, rule["max"] + 1)
    return steps if len(steps) <= rule["max"] else ()


def _in(tree: Tree, folders: list[str], enough: int) -> tuple[Step, ...]:
    """The steps of the folders, in order, until there are `enough`."""
    steps: list[Step] = []
    for folder in folders:
        if len(steps) >= enough:
            break
        package = "__init__.py" in tree.names(folder)
        for name, argv, timeout in _steps(_Below(tree, folder)):
            step = Step(_labelled(name, folder), argv, timeout, folder)
            steps.append(_from_top(step, folder) if package else step)
    return tuple(steps)


def _from_top(step: Step, folder: str) -> Step:
    """A unittest run for a folder that is itself a package, started from the repo's top: `-t .` there makes the
    package's own name importable, which it is not from inside the package. Any other step is left as it was."""
    if step.name.split(" (")[0] != _UT["name"] or "-t" not in step.argv:
        return step
    argv = list(step.argv)
    at = argv.index("-s") + 1
    argv[at] = f"{folder}/{argv[at]}"
    return Step(step.name, tuple(argv), step.timeout)


def _labelled(name: str, folder: str) -> str:
    """A step's name with the sub-project's folder: `pytest (backend)`, `unittest (backend: tests/unit)`."""
    head, sep, inner = name.partition(" (")
    return f"{head} ({folder}: {inner}" if sep else f"{name} ({folder})"


def default_ignored(path: str) -> bool:
    """Whether a repo-relative path is build output a toolchain writes (`__pycache__/`, `*.pyc`, `node_modules/`,
    `target/`, `.DS_Store`): not work, wherever the repo's .gitignore stands."""
    rule = _DATA["default_ignored"]
    *folders, name = path.split("/")
    return any(f in rule["folders"] for f in folders) or any(fnmatch.fnmatchcase(name, p) for p in rule["files"])


def _named(path: str, pattern: str) -> bool:
    """Whether a repo-relative path is the file a pattern names: a pattern with a / in it matches the end of the path,
    any other the file name."""
    if "/" in pattern:
        return fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(path, "*/" + pattern)
    return fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pattern)


def _patterns(steps, *keys: str) -> list[str]:
    """The patterns under these keys of the rules behind the steps."""
    names = {step.name.split(" (")[0] for step in steps}
    return [p for rule in _DATA["rules"] if rule["name"] in names for key in keys for p in rule.get(key, ())]


def config_changed(steps, paths) -> tuple[str, ...]:
    """The changed paths that are runner-config files of the detectors behind these steps (by file name, in any
    folder), in the order given."""
    patterns = _patterns(steps, "config_files", "strict_config_files")
    return tuple(dict.fromkeys(path for path in paths if any(_named(path, pat) for pat in patterns)))


def strict_changed(steps, paths) -> tuple[str, ...]:
    """The changed paths that are files of the runners behind these steps which change what they run or how, with no
    line to read for a skip (`strict_config_files`): any change to one, or a new one, counts."""
    patterns = _patterns(steps, "strict_config_files")
    return tuple(dict.fromkeys(path for path in paths if any(_named(path, pat) for pat in patterns)))
