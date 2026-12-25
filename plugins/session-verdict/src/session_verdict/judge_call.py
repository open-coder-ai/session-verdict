"""Judge: which part of a call's output each of its commands printed."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .judge_errexit import _plain
from .judge_types import _Run
from .model import Event
from .shell import SimpleCommand, launched, runner_topic, runner_words
from .testout import interrupted

_DATA = json.loads(Path(__file__).with_name("data").joinpath("call_output.json").read_text(encoding="utf-8"))
_COLOUR = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_HEAD = re.compile(r"^==> (?P<file>\S[^\n]*?) <==$", re.MULTILINE)
_GOAL = re.compile(_DATA["goal"]["bad"], re.MULTILINE)


@dataclass(frozen=True)
class _Family:
    """One checker's last words; end is None when a run may print many of them."""

    id: str
    topic: str
    commands: tuple[tuple[str, ...], ...]
    end: re.Pattern | None
    ok: re.Pattern | None
    bad: re.Pattern


@dataclass(frozen=True)
class _Said:
    """One result in a call's output: whose, whether it is a failure (None: neither), how many passes, and its text."""

    family: _Family
    bad: bool | None
    count: int
    text: str


@dataclass(frozen=True)
class _Own:
    """What one command of a call said: "pass", "fail" or "" when the output does not show it, and its own text."""

    outcome: str
    text: str = ""
    sure: bool = True  # whether the result is known to be this command's and not another run's of the call


def _compiled(pattern: str | None) -> re.Pattern | None:
    """The pattern with `^` and `$` at every line, or None."""
    return None if pattern is None else re.compile(pattern, re.MULTILINE)


_FAMILIES = tuple(_Family(f["id"], f["topic"], tuple(tuple(c.split()) for c in f["commands"]), _compiled(f.get("end")),
                          _compiled(f.get("ok")), re.compile(f["bad"], re.MULTILINE)) for f in _DATA["families"])


def _families(argv: tuple[str, ...], topic: str) -> tuple[_Family, ...]:
    """The families a runner may print: its own one, else every one of its topic."""
    words = runner_words(argv)
    own = next((f for f in _FAMILIES if any(words[:len(c)] == c for c in f.commands)), None)
    return (own,) if own is not None else tuple(f for f in _FAMILIES if f.topic == topic)


def _results(text: str, families: tuple[_Family, ...]) -> list[_Said]:
    """Every result of the families in the text, in order. Lines of a family that prints many are one result until
    another family's line stands between them."""
    marks = []
    for family in families:
        if family.end is not None:
            marks += [(m.start(), m.end(), family, None) for m in family.end.finditer(text)]
            continue
        marks += [(m.start(), m.end(), family, True) for m in family.bad.finditer(text)]
        if family.ok is not None:
            marks += [(m.start(), m.end(), family, False) for m in family.ok.finditer(text)]
    found: list[tuple[_Family, bool | None, int, list[str]]] = []
    last = 0
    for _, end, family, bad in sorted(marks, key=lambda m: m[:2]):
        line_end = text.find("\n", end)
        end = len(text) if line_end < 0 else line_end  # the whole line, with its counts
        part = text[last:end]
        if bad is None:
            passed = family.ok is not None and family.ok.search(part) is not None and not interrupted(part)
            red = family.bad.search(part) is not None
            found.append((family, True if red else False if passed else None, int(passed), [part]))
        elif found and found[-1][0] is family:
            _, red, passes, parts = found[-1]
            parts.append(part)
            found[-1] = family, red or bad, passes + (not bad), parts
        else:
            found.append((family, bad, int(not bad), [part]))
        last = max(last, end)
    return [_Said(family, bad, passes, "".join(parts)) for family, bad, passes, parts in found]


def _together(said: list[_Said], wanted: int) -> _Own:
    """What several commands said when no result can be given to one of them: a failure among them is not lost, and only
    as many passes as there are commands are a pass of each."""
    text = "".join(s.text for s in said)
    if any(s.bad for s in said):
        return _Own("fail", text, wanted < 2 or all(s.bad for s in said))
    return _Own("pass" if sum(s.count for s in said) >= wanted and all(s.bad is False for s in said) else "", text)


def _under_heads(text: str) -> list[tuple[str, str]]:
    """(file, its text) for each part `tail` or `head` puts under a `==> file <==` line of its own."""
    heads = list(_HEAD.finditer(text))
    return [(m["file"], text[m.end():n.start() if n else len(text)]) for m, n in zip(heads, [*heads[1:], None])]


def _status_line(command: SimpleCommand) -> re.Pattern | None:
    """The line an `echo` with one `$?` prints, its number captured; None for any other command or a text not plain."""
    words = command.argv[1:] if command.argv[:1] == ("echo",) and not command.writes else ()
    text = " ".join(words)
    if text.count("$?") != 1 or "$" in text.replace("$?", "") or "\\" in text or "`" in text or text.startswith("-"):
        return None
    before, after = (re.escape(part) for part in text.split("$?"))
    return re.compile(rf"^{before}(\d{{1,3}}){after}[ \t]*$", re.MULTILINE)


def ends_in_one_line(argv: tuple[str, ...]) -> bool:
    """Whether a linter or type checker prints one last line that holds its whole result, so `| tail` keeps it."""
    words = runner_words(argv)
    return any(f.topic != "test" and f.end is not None and any(words[:len(c)] == c for c in f.commands) for f in _FAMILIES)


class _Call:
    def _echoed(self, run: _Run, output: str) -> int | None:
        """The run's exit code when the next command of the call prints it (`ruff check .; echo "lint: $?"`). A 0 also
        answers for what `&&` joins to the command before the echo; another code only for that command alone."""
        commands: list[SimpleCommand] = self._commands(run.event)
        last = run.index
        while commands[last].connector == "&&":
            last += 1
        alone = last == run.index and (last == 0 or commands[last - 1].connector == ";")
        chain = commands[run.index:last + 1]
        if last + 1 >= len(commands) or commands[last].connector != ";" or any(c.argv[:1] == ("!",) for c in chain) \
                or any(c.pipeline_length != 1 or c.background or c.groups != commands[last + 1].groups for c in chain) \
                or any(c.argv[:1] and c.argv[0] in _DATA["compound"] for c in commands):
            return None
        line = _status_line(commands[last + 1])
        if line is None:
            return None
        same = [k for k, c in enumerate(commands) if (p := _status_line(c)) is not None and p.pattern == line.pattern]
        shown = line.findall(_COLOUR.sub("", output).replace("\r\n", "\n"))
        if len(shown) != len(same):
            return None  # a line is missing, or somebody else printed one like it
        code = int(shown[same.index(last + 1)])
        return code if code == 0 or alone else None

    def _checkers(self, event: Event) -> list[tuple[int, tuple[str, ...], str]]:
        """(index, words, topic) of every known checker of the call."""
        found = []
        for index, command in enumerate(self._commands(event)):
            argv = _plain(command.argv, self.steps)
            if runner_topic(argv) is None and (hidden := launched(argv)) is not None:
                argv = hidden[1]
            if (topic := runner_topic(argv)) is not None:
                found.append((index, argv, topic))
        return found

    def _in_its_file(self, run: _Run, text: str, checkers: list) -> _Own | None:
        """What stands in the file the run wrote its output to, when the call shows such files under their names; None
        when it does not. It is a failure or nothing: a file's last lines never prove a pass."""
        commands, parts = self._commands(run.event), _under_heads(text)
        writers = [i for i, *_ in checkers if commands[i].writes or commands[i].unresolved_writes]
        if not parts or run.index not in writers:
            return None
        written = {os.path.basename(w): i for i in writers for w in commands[i].writes}
        mine = [part for name, part in parts if written.get(os.path.basename(name)) == run.index]
        # a name the command line does not spell out (`v-$t.txt`): what no other command of the call wrote
        open_ = [i for i in writers if commands[i].unresolved_writes]
        if run.index in open_:
            mine += [part for name, part in parts if os.path.basename(name) not in written]
        families = next(_families(a, t) for i, a, t in checkers if i == run.index)
        red = any(s.bad for part in mine for s in _results(part, families))
        return _Own("fail" if red else "", "\n".join(mine), run.index not in open_ or len(open_) == 1)

    def _own(self, run: _Run, output: str) -> _Own | None:
        """What the run itself said in the output of its call; None when no other checker and no loop is in the call, so
        that all of the output is its own."""
        commands: list[SimpleCommand] = self._commands(run.event)
        loop = any(c.argv[:1] and c.argv[0] in _DATA["loops"] for c in commands)
        checkers = self._checkers(run.event)
        mine = next((c for c in checkers if c[0] == run.index), None)
        if mine is None:
            return None
        text = _COLOUR.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
        if (filed := self._in_its_file(run, text, checkers)) is not None:
            return filed
        if len(checkers) < 2 and not loop and mine[2] == "test":
            return None
        _, argv, topic = mine
        if os.path.basename(argv[0]) in _DATA["goal"]["programs"] \
                and any(m.group("goal") in argv[1:] for m in _GOAL.finditer(text)):
            return _Own("fail", text)
        families = _families(argv, topic)
        may = [(i, _families(a, t)) for i, a, t in checkers]
        said = [s for s in _results(text, tuple({f.id: f for _, fs in may for f in fs}.values())) if s.family in families]
        if loop:
            return _together(said, 1)
        # who may have printed these: every checker that shares a family, then without those whose output went to a file
        rivals = [i for i, fs in may if any(f in families for f in fs)]
        shown = [i for i in rivals if not commands[i].writes]
        exact = [i for i, fs in may if len(fs) == 1 and fs[0] in families]
        for group in (rivals, shown, exact):
            if run.index in group and len(said) == len(group):
                one = said[group.index(run.index)]
                return _Own("fail" if one.bad else "pass" if one.bad is False else "", one.text)
        if len(families) > 1:
            # a script or a make goal: only what no checker named in the call prints is left to it
            named = {fs[0].id for _, fs in may if len(fs) == 1}
            said = [s for s in said if s.family.id not in named]
            rivals = [i for i, fs in may if len(fs) > 1 and any(f in families for f in fs)]
        if len(rivals) == 1 and len(said) > 1 and any(s.bad for s in said) and not said[-1].bad:
            return _Own("", said[-1].text)  # somebody else printed one of them: which one is not known
        return _together(said, len(rivals))
