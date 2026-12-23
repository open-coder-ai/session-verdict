"""Judge: whether a test run was aimed at another folder than the project's own tests (a scratch copy, outside)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .judge_names import _program
from .judge_picks import _own_args
from .model import Kind, Status
from .shell import SimpleCommand, is_absolute, native_path, runner_topic, same_path
from .shell import under as below
from .shell_expand import expanded

_PLACE = json.loads(Path(__file__).with_name("data").joinpath("elsewhere.json").read_text(encoding="utf-8"))


def _readable(path: str) -> str | None:
    """The leading part of a path that holds no variable or glob; None when there is none or `..` follows it."""
    parts = path.split("/")
    cut = next((i for i, p in enumerate(parts) if any(c in p for c in _PLACE["unreadable"])), len(parts))
    if ".." in parts[cut:] or path.startswith("~"):
        return None
    return "/".join(parts[:cut]) or ("/" if path.startswith("/") else None)


def _value(word: str, raw: str) -> str:
    """The word as the shell would read it after the call: a variable the call assigns once is its value."""
    return expanded(f"{raw}\n{word}", partial=True).rsplit("\n", 1)[-1] if "$" in word else word


def _targets(args: tuple[str, ...]) -> list[tuple[str, bool]]:
    """Each word that may be a path the run is aimed at, and whether it surely is one: a start folder or a positional
    that no option can have taken as its value."""
    found, option = [], ""
    if args[:1] and args[0] in _PLACE["subcommands"]:
        args = args[1:]
    for arg in args:
        if arg.startswith("-") and arg != "-":
            name, eq, value = arg.partition("=")
            option = "" if eq else name
            if eq and name in _PLACE["start_options"] + _PLACE["top_options"]:
                found.append((value, name in _PLACE["start_options"]))
            continue
        if option not in _PLACE["filter_options"]:
            found.append((arg.partition("::")[0], not option or option in _PLACE["start_options"]))
        option = ""
    return found


class _Place:
    def _elsewhere(self, command: SimpleCommand, argv: tuple[str, ...], raw: str) -> bool:
        """Whether every folder a test run is aimed at is positively not the project's own: outside the repo, or an
        ignored folder that holds none of its test files. A folder that cannot be known answers False, and so does any
        runner but pytest and unittest (a build folder's `make test` runs the project's build) and a run of installed
        packages (`--pyargs`), which may be the project's own."""
        cwd = command.cwd
        if runner_topic(argv) != "test" or cwd is None or not is_absolute(cwd) or "\x00" in cwd \
                or not set(_program(argv)) & set(_PLACE["runners"]) \
                or set(_PLACE["installed_options"]) & set(argv):
            return False
        base = native_path(cwd)
        targets = _targets(_own_args(argv))
        for word, _ in targets:
            path = _readable(_value(word, raw).replace("\\", "/"))
            if path is None or "\x00" in path or not self._other_folder(os.path.join(base, native_path(path))):
                return False
        return any(sure for _, sure in targets) or self._other_folder(base)

    def _other_folder(self, path: str) -> bool:
        """Whether a folder is outside the repo, or ignored by git with no test file of the project in it; asked once."""
        full = os.path.normpath(path)
        if full not in self.places:
            self.places[full] = self._is_other(full)
        return self.places[full]

    def _is_other(self, full: str) -> bool:
        """_other_folder's answer for a normalised path."""
        under = self._under(full)
        if under is None:
            real = os.path.realpath(full)
            return not any(same_path(a, b) or below(b, a) is not None
                           for a, b in ((full, self.root), (real, self.real_root)))
        tests = self.repo.test_files()
        if tests is None or self._ignores_changed() or any(t.startswith(f"{under}/") or t == under for t in tests):
            return False
        real = below(os.path.realpath(full), self.real_root)
        return self._is_ignored(under) and (real is None or real == under or self._is_ignored(real))

    def _is_ignored(self, path: str) -> bool:
        """Whether git ignores the repo path; an unanswerable path is not ignored."""
        try:
            return bool(self.repo.is_ignored(path))
        except Exception:  # noqa: BLE001 - the safe side: the run stays the project's
            return False

    def _ignores_changed(self) -> bool:
        """Whether the session wrote a file that says what git ignores, so "ignored" may be its own doing."""
        if self.ignores is None:
            words = list(self._written())
            for event in self.events:
                if event.kind is Kind.EDIT and event.status is not Status.FAILED:
                    words.append(str(event.detail.get("path")))
                elif event.kind is Kind.SHELL:
                    words += [w for c in self._commands(event) for w in c.writes]
            self.ignores = any(w.replace("\\", "/").endswith(tuple(_PLACE["ignore_files"])) for w in words)
        return self.ignores
