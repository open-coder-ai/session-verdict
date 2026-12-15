"""The re-run setting: what to re-run, and where the commands came from.

The commands come from, in this order: a per-repo file in session-verdict's own state folder (optional), a
.session-verdict.json on the base (still read when one exists, never asked for), else detection from the repo's own
files (detect.py), read at the base commit when a base is known and trusted, else from the working tree. Nothing is
ever taken from the transcript, and nothing is written to the repo.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, replace
from pathlib import Path

from . import fsops, shell
from .gitrepo import BaseInfo, show_file
from .model import Event, Gap, Kind
from .text import inline, plain, scrub, untrusted

FILE = ".session-verdict.json"
_DEFAULT_TIMEOUT = 600
_MAX_TIMEOUT = 86400
# the setup steps' row in the report's Re-runs table
RESERVED = "setup"


@dataclass(frozen=True)
class Step:
    """One fixed argument list to run, with its timeout in seconds."""

    name: str
    argv: tuple[str, ...]
    timeout: int
    cwd: str = ""  # a folder of the repo, relative to its top, to run in; set only by detection (a project below the top)


# where a setting's commands came from
PINNED, FILE_AT_BASE, DETECTED_BASE, DETECTED_HEAD = "pinned", "file", "base", "head"
_PINNED_CAP = 1 << 20


@dataclass(frozen=True)
class Setting:
    """What to re-run: setup steps in order, then the named commands in file order, and where they came from."""

    setup: tuple[Step, ...]
    commands: tuple[Step, ...]
    source: str = FILE_AT_BASE


class SettingError(Exception):
    """The setting file is not in the expected shape; the message says why."""


def _no_duplicates(pairs):
    """Build a JSON object, refusing a key given twice."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise SettingError(f"key `{inline(untrusted(key))}` appears twice")
        out[key] = value
    return out


def _step(name: str, entry) -> Step:
    """One entry: a list of strings, or {"argv": [...], "timeout": n}."""
    timeout = _DEFAULT_TIMEOUT
    if isinstance(entry, dict):
        unknown = sorted(set(entry) - {"argv", "timeout"})
        if unknown:
            raise SettingError(f"{plain(untrusted(name))}: unknown key `{inline(untrusted(unknown[0]))}`")
        if "argv" not in entry:
            raise SettingError(f"{plain(untrusted(name))}: missing `argv`")
        timeout = entry.get("timeout", _DEFAULT_TIMEOUT)
        if type(timeout) is not int or not 1 <= timeout <= _MAX_TIMEOUT:
            raise SettingError(f"{plain(untrusted(name))}: timeout must be a whole number of seconds from 1 to "
                               f"{_MAX_TIMEOUT}")
        entry = entry["argv"]
    if not isinstance(entry, list):
        raise SettingError(f"{plain(untrusted(name))}: must be a list of strings, not a shell string or other value")
    if not entry:
        raise SettingError(f"{plain(untrusted(name))}: the argument list is empty")
    if not all(isinstance(a, str) for a in entry):
        raise SettingError(f"{plain(untrusted(name))}: every argument must be a string")
    if any("\0" in a for a in entry):
        raise SettingError(f"{plain(untrusted(name))}: an argument contains a NUL character")
    return Step(name, tuple(entry), timeout)


def parse_setting(raw: bytes) -> Setting:
    """Parse the setting file's bytes; raise SettingError with the reason for any other shape."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except UnicodeDecodeError as exc:
        raise SettingError("the file is not UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise SettingError(f"not valid JSON (line {exc.lineno}, column {exc.colno})") from exc
    if not isinstance(data, dict):
        raise SettingError("the file must hold a JSON object")
    unknown = sorted(set(data) - {"schema", "setup", "commands"})
    if unknown:
        raise SettingError(f"unknown key `{inline(untrusted(unknown[0]))}`")
    if type(data.get("schema")) is not int or data["schema"] != 1:
        raise SettingError("`schema` must be 1")
    setup = data.get("setup", [])
    if not isinstance(setup, list):
        raise SettingError("`setup` must be a list")
    commands = data.get("commands")
    if not isinstance(commands, dict):
        raise SettingError("`commands` must be an object of named commands")
    if "" in commands:
        raise SettingError("a command has an empty name")
    if RESERVED in commands:
        raise SettingError(f"`{RESERVED}` is a reserved name: the report's Re-runs table uses it for the setup steps")
    return Setting(
        tuple(_step(f"setup {i}", entry) for i, entry in enumerate(setup, 1)),
        tuple(_step(name, entry) for name, entry in commands.items()),
    )


def _gap(code: str, text: str) -> Gap:
    """A gap about the setting, with its text scrubbed."""
    return Gap(code, scrub(text)[0], (), None)


def _words() -> dict[str, str]:
    """The wordings of detect.json (imported late: detect needs this module's Step)."""
    from .detect import WORDS

    return WORDS


def pinned_path(top: Path) -> Path:
    """The optional per-repo file: in session-verdict's own state folder, keyed by the repo's real path. Never in the
    repo."""
    from .cli import _out_dir

    key = hashlib.sha256(os.path.normcase(os.path.realpath(top)).encode("utf-8", "surrogateescape")).hexdigest()[:32]
    return _out_dir(None, "repos").parent / "repos" / f"{key}.json"


def pinned_display(top: Path) -> str:
    """The per-repo file's path as the report shows it, with the home folder as ~."""
    text = str(pinned_path(top))
    home = str(Path.home())
    if home not in ("", os.sep) and text.startswith(home.rstrip(os.sep) + os.sep):
        text = "~" + os.sep + text[len(home.rstrip(os.sep)) + 1:]
    return text


def _inside(path: Path, top: Path) -> bool:
    """Whether path is at or below the repo's top folder, once links are resolved."""
    here = os.path.normcase(os.path.realpath(path))
    root = os.path.normcase(os.path.realpath(top)).rstrip(os.sep)
    return here == root or here.startswith(root + os.sep)


def _read_pinned(top: Path) -> bytes | None:
    """The per-repo file's bytes, or None when there is none or it is not safe to use. It is read only when no part
    of its path is a link, it is a plain file of the user's own, and it is outside the repo: it can name commands, so
    anyone else's file, or one the agent could plant in the repo, is ignored. Nothing is made or changed."""
    path = pinned_path(top)
    if _inside(path, top):
        return None
    try:
        for folder in (path.parent, path.parent.parent):
            if fsops.is_link(os.lstat(folder)):
                return None
        fd = fsops.open_regular(path)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not fsops.mine(info, fd) or info.st_size > _PINNED_CAP:
            return None
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(_PINNED_CAP + 1)[:_PINNED_CAP]
    except OSError:
        return None
    finally:
        os.close(fd)


def _trusted(base: BaseInfo) -> bool:
    """Whether the base commit may be read for the repo's own files: one commit, not moved, shown unchanged, and
    either taken independently or recorded by the hook before the session."""
    return (base.commit is not None and not base.moved and not base.unshown
            and (base.independent or base.recorded))


def load_setting(repo: Path, base: BaseInfo, has_commits: bool = True) -> tuple[Setting | None, Gap | None]:
    """What to re-run, and a gap. The gap says why there is none, or (code detected_head) that the commands were
    detected from the changed tree (read when there is no trusted base, or when the base holds no runner files)."""
    from .detect import BaseTree, WorkTree, detect

    words = _words()
    raw = _read_pinned(repo)
    if raw is not None:
        try:
            return replace(parse_setting(raw), source=PINNED), None
        except SettingError as exc:
            return None, _gap("invalid_setting", f"nothing was re-run: the per-repo file {pinned_display(repo)} is "
                                                 f"invalid: {exc}")
    if _trusted(base):
        where = untrusted(base.ref or base.commit[:12])
        raw = show_file(repo, base.commit, FILE)
        if raw is not None:
            try:
                return parse_setting(raw), None
            except SettingError as exc:
                return None, _gap("invalid_setting", f"nothing was re-run: {FILE} on the base {plain(where)} is "
                                                     f"invalid: {exc}")
        steps = detect(BaseTree(repo, base.commit))
        if steps:
            return Setting((), steps, DETECTED_BASE), None
        # a base with no runner files (a new project the agent built from nothing): the changed tree is the only
        # place left to look, and the report says so
    if not has_commits:
        return None, _gap("no_base", words["no_commit"])
    steps = detect(WorkTree(repo))
    if steps:
        return Setting((), steps, DETECTED_HEAD), Gap("detected_head", words["head_gap"], ("reruns",), None)
    return None, _gap("no_setting", words["nothing"].format(path=f"`{pinned_display(repo)}`"))


def source_line(setting: Setting | None) -> str | None:
    """The report's one line naming where the re-run commands came from; None when nothing was re-run."""
    return None if setting is None else f"Commands {_words()[setting.source]}."


def suggest(events: list[Event]) -> str | None:
    """A setting built from recorded runner commands, one per topic, first seen; None when none is recognised."""
    found: dict[str, list[str]] = {}
    for event in sorted(events, key=lambda e: e.seq):
        if event.kind != Kind.SHELL:
            continue
        for cmd in shell.parse(event.detail["command"], event.detail.get("cwd") or "."):
            topic = shell.runner_topic(cmd.argv)
            if topic and topic not in found:
                found[topic] = [untrusted(arg) for arg in cmd.argv]
    if not found:
        return None
    return json.dumps({"schema": 1, "commands": found}, separators=(", ", ": "))
