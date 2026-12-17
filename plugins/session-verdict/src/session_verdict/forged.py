"""Best-effort sign that a session added code which can fake the re-run's own result (data/forged.json).

The code under test runs in the re-run's own process, so it can rewrite a results file, print a runner's summary and
exit 0; the live record in stream.py catches the plain cases, and this reads what the session added. It looks only at
changed Python source files that are not tests, and names them; it never claims the code forges anything.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .risk import is_test

_DATA = json.loads(Path(__file__).with_name("data").joinpath("forged.json").read_text(encoding="utf-8"))
_PATTERN = re.compile("|".join(_DATA["patterns"]))
_SUFFIXES = tuple(_DATA["suffixes"])


def suspicious(hunks) -> tuple[str, ...]:
    """The changed source files (not tests) with an added line that matches one of the patterns, in path order."""
    return tuple(sorted({h.path for h in hunks
                         if h.path.endswith(_SUFFIXES) and not is_test(h.path)
                         and any(_PATTERN.search(line) for line in h.added)}))


def reason(paths: tuple[str, ...], shown) -> str:
    """The Partly done sentence for these files; `shown` formats a list of paths."""
    return (f"the session added code to {shown(paths)} that can end a process before the test runner reports or "
            "rewrite its results, which code under test could use to fake its own result (best-effort: this does not "
            "look for every way)")
