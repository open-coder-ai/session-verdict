"""The re-run setting: parsed from the base branch only, and a suggested one built from the record."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from . import shell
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


@dataclass(frozen=True)
class Setting:
    """What to re-run: setup steps in order, then the named commands in file order."""

    setup: tuple[Step, ...]
    commands: tuple[Step, ...]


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


def load_setting(repo: Path, base: BaseInfo) -> tuple[Setting | None, Gap | None]:
    """Read the setting from the base commit, never from the working tree; a gap says why there is none."""
    if base.commit is None:
        return None, _gap("no_base", f"nothing was re-run: there is no base commit to read {FILE} from")
    if base.moved:
        return None, _gap("no_base", f"nothing was re-run: the base moved during the session, so {FILE} was not read")
    if base.unshown:
        return None, _gap("no_base", f"nothing was re-run: the base could not be shown unchanged during the session, "
                                     f"so {FILE} was not read")
    if not (base.independent or base.recorded):
        return None, _gap("no_base", f"nothing was re-run: the base came from a ref the agent could change, so {FILE} was not read")
    raw = show_file(repo, base.commit, FILE)
    where = untrusted(base.ref or base.commit[:12])
    if raw is None:
        return None, _gap("no_setting", f"No `{FILE}` on base `{inline(where)}`, so nothing was re-run.")
    try:
        return parse_setting(raw), None
    except SettingError as exc:
        return None, _gap("invalid_setting", f"nothing was re-run: {FILE} on the base {plain(where)} is invalid: "
                                             f"{exc}")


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
