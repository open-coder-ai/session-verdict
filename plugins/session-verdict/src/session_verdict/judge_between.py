"""Judge: the problems between two runs."""

from __future__ import annotations

import os
import sys

from .judge_data import (
    _KEYWORDS,
    _NAME_PART,
    _NO_WRITE_TOOLS,
    _NOHUP,
    _NOT_SOURCE,
    _NOT_SOURCE_STEMS,
    _SOURCE,
    _UNSAFE_DIRS,
    _UNSAFE_NAMES,
)
from .judge_errexit import _plain
from .judge_text import _env_step, _exports_all, _listed_form, _odd_assignment, _unlisted_option
from .judge_types import _Run, _Target
from .model import Event, Kind, Status
from .readonly import expansion, unlisted
from .shell import SimpleCommand, assigned_only, is_absolute, native_path, parse, runner_topic
from .shell import under as below
from .text import inline, redact, scrub


class _Between:
    def _between(self, first: _Run, last: _Run):
        """Each (event, command) from the end of the first run's pipeline to the start of the last run's; a tool call gives None."""
        for event in self.events:
            if not first.event.seq <= event.seq <= last.event.seq:
                continue
            if event.kind in (Kind.EDIT, Kind.TOOL, Kind.SPAWN, Kind.CHILD_SPAWN):
                yield event, None
            elif event.kind is Kind.SHELL:
                commands = self._commands(event)
                low, high = 0, len(commands)
                if event.seq == first.event.seq:
                    low = next((i for i in range(first.index, len(commands)) if commands[i].connector != "|"),
                               len(commands)) + 1
                if event.seq == last.event.seq:
                    high = max(last.index - commands[last.index].pipeline_index, 0)
                for command in commands[low:high]:
                    yield event, command

    def _first_problem(self, first: _Run, last: _Run, clearing: bool) -> str | None:
        """What between two runs is off the allow-lists, named: reads always, installs and source edits to clear."""
        for event, command in self._between(first, last):
            problem = self._problem(event, command, clearing)
            if problem is not None:
                return problem
        for event in self.events:
            if event.kind is Kind.SHELL and first.event.seq <= event.seq < last.event.seq:
                for word in assigned_only(event.detail.get("command") or ""):
                    if _odd_assignment(word):
                        name = inline(redact(word.partition("=")[0]))
                        return f"`{name}` is set on a line of its own, outside the allowed settings"
        return None

    def _tests_changed(self, first: _Run, last: _Run) -> str | None:
        """What may have changed the tests or their configuration between two runs, for the later one to clear."""
        return self._first_problem(first, last, True)

    def _problem(self, event: Event, command: SimpleCommand | None, clearing: bool) -> str | None:
        """Why a step between runs may change the tests or their configuration, named; None when it is on an allow-list."""
        if command is None:
            if event.kind is Kind.EDIT:
                if event.status is Status.FAILED or (clearing and self._source_path(event.detail.get("path"))):
                    return None
                return f"`{self._shown_path(event.detail.get('path'))}` was edited and may not be a code file"
            if event.kind is Kind.SPAWN and self._readable(str(event.detail.get("agent_id"))):
                return None  # the helper's own record was read: each thing it did is judged here by itself
            if event.kind is Kind.TOOL and event.name in _NO_WRITE_TOOLS:
                return None
            return f"a tool call or an agent ({inline(redact(str(event.detail.get('name') or event.kind.value)))}) ran"
        raw = event.detail.get("command") or ""
        text = f"`{inline(redact(' '.join(command.argv) or raw.strip()))}`"
        if command.unparsed or command.writes or command.unresolved_writes:
            return f"{text} wrote to a file or could not be read"
        argv = _plain(command.argv, self.steps)
        if not argv:
            return None
        head = os.path.basename(argv[0])
        if head in _KEYWORDS["openers"] or head in _KEYWORDS["closers"]:
            return None
        if head in ("export", "unset") and (name := _env_step(head, argv[1:])) is not None:
            return f"`{head}` sets `{inline(redact(name))}`, which is not an allowed setting ({text})"
        if head == "set" and _exports_all(argv[1:]):
            return f"{text} passes on every later setting, and none is an allowed one"
        bad = unlisted(argv)
        if bad is None:
            found = expansion(raw)
            if found is not None:
                return f"`{inline(redact(found))}` in the call may run a command"
            if command.background or event.detail.get("background"):
                return f"{text} ran in the background"
            return None
        if runner_topic(argv) in ("test", "lint", "typecheck"):
            option = _unlisted_option(argv)
            found = next((a for a in argv if expansion(a)), None)
            if found is not None:
                return f"`{inline(redact(found))}` in {text} may run a command"
            return None if option is None else f"`{inline(redact(option))}` is not a known option of the test tool in {text}"
        if clearing and _listed_form(argv):
            return None
        # a program listed only in exact forms (`python3`) answers with all its words: they are a script's, not options
        if bad in (head, " ".join(argv[1:]), argv[1] if head == "git" and len(argv) > 1 else head):
            return f"{text} may change files"
        return f"`{inline(redact(bad))}` is not a known option of `{inline(redact(head))}` in {text}"

    def _shown_path(self, path) -> str:
        """An edited path as the report shows it: repo-relative when inside the repo."""
        text = str(path)
        under = self._under(text if is_absolute(text) else os.path.join(self.root, text))
        return inline(redact(scrub(under if under else text)[0]))

    def _under(self, path: str) -> str | None:
        """The repo-relative path when path lies strictly below the repo, else None: first as written (`..` folded),
        then with links followed on both sides, so a repo reached through a link still matches. A path that cannot be
        resolved keeps the first answer; a sibling that merely shares the repo's name as a prefix is outside."""
        path = native_path(path)
        for full, root in ((os.path.normpath(path), self.root), (os.path.realpath(path), self.real_root)):
            rest = below(full, root)
            if rest is not None:
                return rest
        return None

    def _source_path(self, path) -> bool:
        """Whether a path is positively source: a source extension, and no test, config, tool, library or odd name."""
        if not isinstance(path, str) or not path or "\x00" in path or not path.isascii() or ".." in path.split("/"):
            return False
        under = self._under(path if is_absolute(path) else os.path.join(self.root, path))
        if under is None:
            return False
        shown = [p for p in under.split("/") if p]
        parts = [p.lower() for p in shown]
        if not parts:
            return False
        base, ext = os.path.splitext(parts[-1])
        named = any(p.startswith(".") or any(m in _NOT_SOURCE or m.startswith(_NOT_SOURCE_STEMS)
                                             for m in (m.lower() for m in _NAME_PART.findall(p))) for p in shown)
        return ext.lstrip(".") in _SOURCE and not named \
            and not _UNSAFE_DIRS.intersection(parts[:-1]) and base not in _UNSAFE_NAMES \
            and not (ext == ".py" and base in sys.stdlib_module_names)

    def _background_before(self, last: _Run) -> str | None:
        """The first command started in the background before the run that is neither read-only nor a plain run."""
        for event in self.events:
            if event.seq > last.event.seq:
                break
            if event.kind is not Kind.SHELL:
                continue
            nohup = _NOHUP.search(event.detail.get("command") or "") is not None
            for index, command in enumerate(self._commands(event)):
                if event.seq == last.event.seq and index >= last.index:
                    break
                argv = _plain(command.argv, self.steps)
                if not argv or not (command.background or event.detail.get("background") or nohup):
                    continue
                if unlisted(argv) is None or (runner_topic(argv) in ("test", "lint", "typecheck")
                                              and _unlisted_option(argv) is None):
                    continue
                return f"`{inline(redact(' '.join(command.argv)))}`"
        return None

    def _ran_itself(self, name: str) -> bool:
        """Whether the configured step's re-run passed and ran the step's own command, not another one."""
        result, step = self.reruns.get(name), next((s for s in self.steps if s.name == name), None)
        return (result is not None and result.outcome == "pass" and step is not None
                and _plain(result.argv, self.steps) == _plain(step.argv, self.steps))

    def _readable(self, agent: str) -> bool:
        """Whether the agent's record was read and linked, so its events count."""
        info = self.timeline.agents.get(agent)
        return info is not None and info.linked

    def _commands(self, event: Event) -> list[SimpleCommand]:
        """The event's command line, parsed once; it is only read, never run."""
        if event.seq not in self.parsed:
            self.parsed[event.seq] = parse(event.detail.get("command") or "", event.detail.get("cwd"))
        return self.parsed[event.seq]

    def _targets(self, topic: str) -> tuple[_Target, ...]:
        """The configured commands a topic covers, or the topic's runners when none is configured (none for all)."""
        if topic == "all":
            return tuple(_Target(s, runner_topic(s.argv) or s.name) for s in self.steps)
        chosen = tuple(_Target(s, topic) for s in self.steps if s.name == topic or runner_topic(s.argv) == topic)
        return chosen or (_Target(None, topic),)
