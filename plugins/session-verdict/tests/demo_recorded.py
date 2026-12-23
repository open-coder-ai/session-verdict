"""The demo page of the unchanged `partial` fixture run, built fresh.

The committed docs/demo/partial.html now shows a variant of that session, so that it reads Partly done as its name
promises. The history checks (main's report.md in parity/, the facts in plain_before.json) were recorded from the run
with no change, so they are held against that same run.
"""
from __future__ import annotations

import functools
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import build_demo


@functools.cache
def partial_page() -> str:
    """session-verdict-report.html of the `partial` fixture as it is, built by the demo builder."""
    fixture, commands, _ = build_demo.SCENARIOS["partial"]
    saved = build_demo.SCENARIOS["partial"]
    build_demo.SCENARIOS["partial"] = (fixture, commands, None)
    try:
        with tempfile.TemporaryDirectory() as out:
            build_demo._scenario("partial", Path(out))
            return (Path(out) / "partial.html").read_text(encoding="utf-8")
    finally:
        build_demo.SCENARIOS["partial"] = saved
