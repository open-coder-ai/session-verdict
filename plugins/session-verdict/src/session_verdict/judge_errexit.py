"""Judge: whether a shell keeps going after a failed command."""

from __future__ import annotations

import os
import re

from .judge_data import _ERREXIT_PLAIN, _INSTALLS, _KEYWORDS, _LEADING, _NEUTRAL, _SET_LETTERS, _SET_NAMES
from .setting import Step
from .shell import SimpleCommand, runner_topic


def _plain(argv: tuple[str, ...], steps: tuple[Step, ...]) -> tuple[str, ...]:
    """argv as a run is recognised: leading `!` and compound keywords dropped, `python -m tool` as a configured `tool`."""
    start = 0
    while start < len(argv) and argv[start] in _LEADING:
        start += 1
    argv = argv[start:]
    if len(argv) > 2 and re.fullmatch(r"python[\d.]*", os.path.basename(argv[0])) and argv[1] == "-m" \
            and any(s.argv[:1] == (argv[2],) for s in steps):
        return argv[2:]
    return argv


def _neutral(argv: tuple[str, ...]) -> bool:
    """Whether a command only sets the shell up (cd, export, echo), so its failure is not what a test run's exit says."""
    return bool(argv) and os.path.basename(argv[0]) in _NEUTRAL


def _set_pipefail(words: tuple[str, ...], on: bool) -> bool:
    """Whether pipefail is on after a `set` with these words: read left to right, off when any word is not understood."""
    i = 0
    while i < len(words):
        word, i = words[i], i + 1
        if word == "--":
            return on
        if len(word) < 2 or word[0] not in "-+" or word.startswith(("--", "-+", "+-")) or not word[1:].isalpha():
            return False
        for letter in word[1:]:
            if letter == "o":
                if i == len(words):
                    continue
                name, i = words[i], i + 1
                if name not in _SET_NAMES:
                    return False
                on = word[0] == "-" if name == "pipefail" else on
            elif letter not in _SET_LETTERS:
                return False
    return on


def _errexit_change(argv: tuple[str, ...]) -> bool | None:
    """True when the command turns errexit on, False when it turns it off or may, None when it leaves it alone."""
    if not argv:
        return None
    if argv[0] in _KEYWORDS["unknown"]:
        return False
    if argv[0] != "set":
        return None
    change, words, i = None, argv[1:], 0
    while i < len(words):
        word, i = words[i], i + 1
        if word == "--":
            break
        if "$" in word or "`" in word:
            change = False
        elif word[:1] in "-+" and len(word) > 1 and not word.startswith("--"):
            for letter in word[1:]:
                if letter == "e":
                    change = word[0] == "-"
                elif letter == "o" and i < len(words):
                    i += 1
                    if words[i - 1] == "errexit" or "$" in words[i - 1]:
                        change = word[0] == "-" and "$" not in words[i - 1]
    return change


def _errexit(argv: tuple[str, ...]) -> bool:
    """Whether the command is `set` turning on errexit, so the call stops at its first failing command."""
    return _errexit_change(argv) is True


def _errexit_safe(argv: tuple[str, ...], steps: tuple[Step, ...]) -> bool:
    """Whether a command in its plain form cannot change shell options or define a function: a listed program, a runner, a step."""
    argv = _plain(argv, steps)
    if not argv or argv[0] in _KEYWORDS["openers"] or argv[0] in _KEYWORDS["closers"]:
        return True
    if argv[0] in _ERREXIT_PLAIN or runner_topic(argv) is not None or any(argv[:len(p)] == p for p in _INSTALLS):
        return True
    return any(argv[:len(s.argv)] == s.argv for s in steps)


def _errexit_states(commands: list[SimpleCommand], steps: tuple[Step, ...] = ()) -> list[bool]:
    """Per command, whether errexit is known on at it and it is a plain top-level command it applies to."""
    states, on, depth = [], False, 0
    for k, c in enumerate(commands):
        head = c.argv[0] if c.argv else ""
        depth = max(depth - (head in _KEYWORDS["closers"]), 0)
        # a command in a group, a compound statement, a pipeline's earlier stage, or one only maybe reached
        first = max(k - c.pipeline_index, 0)
        reached = first == 0 or commands[first - 1].connector == ";"
        states.append(on and not c.groups and not depth and head not in _LEADING
                      and c.pipeline_index == c.pipeline_length - 1 and reached)
        change = _errexit_change(c.argv)
        if (change is False or (change is None and not _errexit_safe(c.argv, steps))) and "(" not in c.groups:
            on = False
        elif change and not c.groups and not depth and reached and c.pipeline_length == 1 and not c.background:
            on = True
        depth += head in _KEYWORDS["openers"]
    return states
