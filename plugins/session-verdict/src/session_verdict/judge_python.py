"""Judge: a Python version that the report names for its tests has to be one that a run shows."""

from __future__ import annotations

import dataclasses
import os
import re

from .judge_said import _BACKED
from .judge_types import _Run, _Target
from .model import Judgement, Kind, Level
from .said import report_sentences
from .testout import plain_text
from .text import unmark

PYTHON_REASON = "python version not shown"
# "on Python 3.10", "with py310", "(Python 3.12)", and the list after it; a bare "on 3.10" is not read
_VERSION = r"3(?:\.\d{1,2}){1,2}"
_NAMED = rf"(?:(?:C?Python|py)\s?{_VERSION}|py3\d{{1,2}}\b)"
# "in" and "for" name it only right after the pass word: "support for Python 3.12" and "a bug in Python 3.10" do not
_LEAD = r"(?:\b(?:on|with|under|using|against)|\b(?:pass(?:es|ed|ing)?|green)\s+(?:in|for))\s+(?:both\s+)?"
_CLAIMED = re.compile(rf"(?:{_LEAD}|\(\s*(?:(?:on|with)\s+)?){_NAMED}"
                      rf"(?:(?:\s?,\s?(?:and\s+)?|\s+and\s+|\s?&\s?|\s?/\s?)(?:{_NAMED}|{_VERSION}))*", re.IGNORECASE)
_EACH = re.compile(rf"{_VERSION}|(?<=py)3\d{{1,2}}", re.IGNORECASE)
# "3.10+" and "3.10 or later" name a range that is supported, not a version that ran
_RANGE = re.compile(r"\s?(?:\+|or\s+(?:later|newer|higher|above))", re.IGNORECASE)
_PASSES = re.compile(r"\b(?:pass(?:es|ed|ing)?|green|succe\w+|ran|tested|verified)\b", re.IGNORECASE)
_HEADER = re.compile(r"^platform \S+ -- Python (\d+\.\d+(?:\.\d+)?)", re.MULTILINE)
_ASKED = re.compile(r"^Python (\d+\.\d+(?:\.\d+)?)\s*$", re.MULTILINE)
_PROGRAM = re.compile(r"(?:python|py)(3\.\d{1,2})(?:\.exe)?")
_TOX = re.compile(r"(?<![\w.])py(3)\.?(\d{1,2})(?![\w.])")
_OPTION = re.compile(r"(?:--python|-p)(?:=| )?(?:python)?(3\.\d{1,2}(?:\.\d+)?)|-(3\.\d{1,2})")
# what may put another interpreter behind the same name
_SWITCHES = re.compile(r"\b(?:activate|deactivate|pyenv|conda|source)\b|\bPATH=")


def named_versions(sentence: str) -> list[str]:
    """The Python versions the sentence says something of, as "3.12" or "3.12.3", in order."""
    text = unmark(sentence).replace("`", "")
    found = []
    for m in _CLAIMED.finditer(text):
        if _RANGE.match(text, m.end()):
            continue
        found += [v if "." in v else f"{v[0]}.{v[1:]}" for v in _EACH.findall(m.group())]
    return list(dict.fromkeys(found))


def _covers(shown: str, named: str) -> bool:
    """Whether a shown version is the named one; a patch number counts only when both give one."""
    a, b = shown.split("."), named.split(".")
    return all(x == y for x, y in zip(a, b))


class _Python:
    def _as_run_on(self, judgements: list[Judgement], text: str) -> list[Judgement]:
        """The judgements, with a backed test claim opened when it, or the report's sentence on it, names a Python
        version that no current passing run shows."""
        backed = [k for k, j in enumerate(judgements) if j.level in _BACKED and j.claim.topic in ("test", "all")]
        if not backed:
            return judgements
        wanted: dict[str, int] = {}
        for k in backed:
            for version in named_versions(judgements[k].claim.text):
                wanted.setdefault(version, k)
        for sentence in report_sentences(text):
            if _PASSES.search(sentence) and not self._denied(sentence):
                for version in named_versions(sentence):
                    wanted.setdefault(version, backed[0])
        if not wanted:
            return judgements
        shown = self._pythons()
        missing: dict[int, list[str]] = {}
        for version, k in wanted.items():
            if not any(_covers(s, version) for s in shown):
                missing.setdefault(k, []).append(version)
        out = list(judgements)
        for k, versions in missing.items():
            named = " and ".join(versions)
            seen = f"the runs show Python {', '.join(sorted(shown))}" if shown else \
                "no run shows which Python it ran on"
            why = f"{out[k].evidence}; the report names Python {named}, and {seen}"
            out[k] = dataclasses.replace(out[k], level=Level.CANT_TELL, evidence=why, reason=PYTHON_REASON)
        return out

    def _pythons(self) -> set[str]:
        """The Python versions that the passing, still current test runs of the session show."""
        end = self.events[-1].seq + 1
        shown: set[str] = set()
        for run in self._found((_Target(None, "test"), *self._targets("test")), end, None, False):
            if run.outside or self._outcome(run, end)[0] != "pass" or self._staler(run, end) is not None:
                continue
            shown |= self._python_of(run, end)
        for rerun in self.reruns.values():
            if rerun.outcome == "pass":
                shown |= {m for arg in rerun.argv[:1] for m in _PROGRAM.findall(os.path.basename(arg))}
        return shown

    def _python_of(self, run: _Run, end: int) -> set[str]:
        """The versions this run's own words or output show."""
        command = self._commands(run.event)[run.index]
        argv = command.argv
        heads = [os.path.basename(w) for w in argv]
        found = {m.group(1) for w in heads if (m := _PROGRAM.fullmatch(w))}
        line = " ".join(argv)
        if heads and heads[0] in ("uv", "uvx", "py", "hatch", "pipenv", "poetry", "pdm"):
            found |= {a or b for a, b in _OPTION.findall(line)}
        if heads and heads[0] in ("tox", "nox") or "tox" in heads:
            found |= {f"{a}.{b}" for a, b in _TOX.findall(line)}
        said = plain_text(self._said(run, end))
        found |= set(_HEADER.findall(said))
        return found or self._asked_python(run, argv)

    def _asked_python(self, run: _Run, argv: tuple[str, ...]) -> set[str]:
        """The answer to `<the same program> --version`, asked in this call or an earlier one with nothing between that
        may put another interpreter behind the name."""
        program = argv[0] if argv else ""
        answer: set[str] = set()
        for event in self.events:
            if event.seq > run.event.seq:
                break
            if event.kind is not Kind.SHELL:
                continue
            commands = self._commands(event)
            if event.seq < run.event.seq and _SWITCHES.search(event.detail.get("command") or ""):
                answer = set()
            upto = run.index if event.seq == run.event.seq else len(commands)
            for command in commands[:upto]:
                if command.argv[:1] == (program,) and command.argv[1:] in (("--version",), ("-V",)):
                    said = _ASKED.findall(plain_text(event.detail.get("output") or ""))
                    answer = set(said) if len(said) == 1 else set()
                elif command.argv[:1] and command.argv[0] in ("source", ".", "conda", "pyenv"):
                    answer = set()
        return answer
