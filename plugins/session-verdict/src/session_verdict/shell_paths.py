"""Shell parser: path spellings (POSIX and Windows) and program names."""

import json
import ntpath
import os
import posixpath
import re
from pathlib import Path

# the spellings a Windows command may use for a program (`py -3`, `pytest.exe`), as data
_WINDOWS = json.loads(Path(__file__).with_name("data").joinpath("windows_programs.json").read_text(encoding="utf-8"))
_PROGRAM_SUFFIXES = tuple(_WINDOWS["suffixes"])
_PROGRAM_ALIASES = _WINDOWS["aliases"]
_LAUNCHER_SELECTOR = re.compile(_WINDOWS["launcher_selector"] + "$")


def _on_windows(windows: bool | None) -> bool:
    return os.name == "nt" if windows is None else windows


_DRIVE_PATH = re.compile(r"[A-Za-z]:(?:[\\/]|$)")
_BASH_DRIVE = re.compile(r"/([A-Za-z])(?:/|$)")


def bash_path(path: str, windows: bool | None = None) -> str:
    """The Git Bash spelling of a Windows drive path: `C:\\a\\b` and `C:/a/b` become `/c/a/b`. Anything else, and
    every path off Windows, is returned as given: a POSIX shell reads `C:/a` as a relative name."""
    if not isinstance(path, str) or not _on_windows(windows) or not _DRIVE_PATH.match(path):
        return path
    return posixpath.normpath("/" + path[0].lower() + "/" + path[2:].replace("\\", "/").lstrip("/"))


def native_path(path: str, windows: bool | None = None) -> str:
    """The path as Windows names it: `/c/a/b` (Git Bash) and `C:/a/b` become `C:\\a\\b`. Unchanged off Windows."""
    if not isinstance(path, str) or not _on_windows(windows):
        return path
    m = _BASH_DRIVE.match(path)
    if m:
        return ntpath.normpath(m.group(1).upper() + ":\\" + path[m.end():].replace("/", "\\"))
    return ntpath.normpath(path) if _DRIVE_PATH.match(path) else path


def is_absolute(path: str, windows: bool | None = None) -> bool:
    """Whether a path from a transcript or a command names one place: rooted, or a drive path on Windows. A name with
    a drive and no root (`C:a`) and a bare `\\a` are not absolute (3.13 changed what os.path.isabs says of the latter)."""
    if path.startswith("/"):
        return True
    return _on_windows(windows) and (bool(_DRIVE_PATH.match(path)) or path.startswith("\\\\"))


def path_key(path: str, windows: bool | None = None) -> str:
    """The path in the one form two spellings of a place share: normalised, and on Windows in its native spelling and
    case (`os.path.normcase`, which folds case and slashes). Off Windows, `os.path.normpath`."""
    if not _on_windows(windows):
        return os.path.normpath(path)
    return ntpath.normcase(ntpath.normpath(native_path(path, True)))


def _names(path: str) -> list[str]:
    """A Windows path's drive and folder names, as written, from its native spelling."""
    drive, rest = ntpath.splitdrive(ntpath.normpath(native_path(path, True)))
    return [drive, *(n for n in rest.split("\\") if n)]


def under(path: str, root: str, windows: bool | None = None) -> str | None:
    """The `/`-separated path below root when path is strictly below it, else None. A sibling that shares root's name as
    a prefix is outside. On Windows the names compare as `os.path.normcase` folds them, in any spelling of the place."""
    if not _on_windows(windows):
        prefix = root.rstrip("/") + "/"
        return path[len(prefix):] if path.startswith(prefix) else None
    names, base = _names(path), _names(root)
    n = len(base)
    if len(names) <= n or [ntpath.normcase(x) for x in names[:n]] != [ntpath.normcase(x) for x in base]:
        return None
    return "/".join(names[n:])


def same_path(a: str, b: str, windows: bool | None = None) -> bool:
    """Whether two spellings name one place: equal off Windows; equal as `path_key` folds them on it."""
    return a == b if not _on_windows(windows) else path_key(a, True) == path_key(b, True)


def inside(path: str, root: str, windows: bool | None = None) -> bool:
    """Whether path is root or lies below it (see `under`)."""
    if not _on_windows(windows):
        return path == root or under(path, root, False) is not None
    return path_key(path, True) == path_key(root, True) or under(path, root, True) is not None


def program(word: str, windows: bool | None = None) -> str:
    """The program a command word names: its last component; on Windows also in lower case without `.exe`, so
    `C:/Python/python.exe` is `python`, and the `py` launcher is `python` (names are data/windows_programs.json)."""
    if not _on_windows(windows):
        return os.path.basename(word)
    name = ntpath.basename(word)
    lower = name.lower()
    for suffix in _PROGRAM_SUFFIXES:
        if lower.endswith(suffix) and len(lower) > len(suffix):
            lower = lower[: -len(suffix)]
            break
    return _PROGRAM_ALIASES.get(lower, lower)
