#!/usr/bin/env python3
"""Write one synthetic report page for each of the four verdicts, to look at in a browser.

    python3 plugins/session-verdict/tools/sample_pages.py OUT_DIR

Writes done.html, partly-done.html, not-done.html and cant-tell.html. Every value is made up: the pages show the
layout and are not the result of a check. Each uses the report's own renderer.
"""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from session_verdict.asks import AskRow, Asks
from session_verdict.html_report import render_html
from session_verdict.model import Claim, Gap, Judgement, Level, RerunResult, Verdict
from session_verdict.prohibitions import Break, Prohibition, Prohibitions
from session_verdict.report import Outcome, RunFacts
from session_verdict.risk import ReadFirst, Row
from session_verdict.verdict import DONE_WHY, Decision

REQUEST = ("Add a CSV export to the invoices page.\nInclude the tax column, and export only the rows the filters show.\n"
           "Do not push to main.")


def _claim(number: int, text: str, level: Level, evidence: str, seq: int | None = None, topic: str = "test",
           count: int | None = None) -> Judgement:
    claim = Claim(f"c{number}", text, topic, "all", count, 50, "main", True)
    return Judgement(claim, level, evidence, "main agent", seq, "", ())


def _facts(number: int) -> RunFacts:
    return RunFacts(f"{number:08d}-0000-4000-8000-000000000000", "feature/export", "1c2d3e4" + "f" * 33,
                    "9a8b7c6" + "d" * 33, "main", "5f6e7d8" + "0" * 33, "independently",
                    "~/.local/state/session-verdict/.../record.json", "--base")


def _asks(*rows: AskRow) -> Asks:
    return Asks(rows, ("Met means a named test passed and uses changed code.",), REQUEST, (), REQUEST)


def _outcome(number: int, decision: Decision, claims: tuple[Judgement, ...], **more) -> Outcome:
    edits = (("portal/export.py", 3), ("tests/test_export.py", 1))
    ranked = ReadFirst((Row("HIGH", "portal/export.py", "No test mentions it, +96 -22"),
                        Row("LOW", "tests/test_export.py", "Test file")))
    base = Outcome(decision, claims, (), (), 0, 0, _facts(number), ranked, edits=edits, rerun_asked=False,
                   uncommitted=())
    return dataclasses.replace(base, **more)


def done() -> Outcome:
    return _outcome(
        1, Decision(Verdict.DONE, DONE_WHY, (), ()),
        (_claim(1, "All 46 tests pass.", Level.IN_SESSION, "`python3 -m pytest` exit 0, record line 212", 212, count=46),
         _claim(2, "Lint is clean.", Level.IN_SESSION, "`ruff check .` exit 0, record line 230", 230, topic="lint")),
        asks=_asks(AskRow("Met", "CSV export of the invoices table",
                          "`tests/test_export.py::test_downloads_a_csv` passed and uses changed code")))


def partly_done() -> Outcome:
    gap = Gap("uncommitted_included", "The check also ran 1 uncommitted file (`portal/export.py`).", ("every",),
              "commit them")
    line = "The check also ran 1 uncommitted file (`portal/export.py`). Affects: every claim. Next: commit them."
    mine = ("**Files changed after the last check.** `notes/todo.md` changed after the last recorded test run. It was "
            "already changed, not committed, when the session started.")
    failed = "**The agent reports a failure:** \"394 passed and 10 failed\"."
    evidence = "`python3 -m pytest` in the session: 394 passed, 10 failed, record line 512"
    return _outcome(
        2, Decision(Verdict.PARTLY, "the agent said 10 tests fail, and the record shows the same.", (failed, mine),
                    (line,), (gap,), (mine,), (mine,)),
        (_claim(1, "394 passed and 10 failed in 8m 11s.", Level.IN_SESSION, evidence, 512),
         _claim(2, "394 passed and 10 failed.", Level.IN_SESSION, evidence, 512),
         _claim(3, "404 passed and 0 failed.", Level.FAILED, evidence, 512)),
        asks=_asks(AskRow("Met", "CSV export of the invoices table", "a named test passed and uses changed code"),
                   AskRow("Not shown", "Include the tax column", "no test cited")),
        uncommitted=("portal/export.py",))


def not_done() -> Outcome:
    fails = ("**`test` fails now.** It passed in the session (record line 880) but fails on a fresh copy: 2 failed, "
             "44 passed. It may have needed something outside the project.")
    claimed = ("**Claimed a pass after a failed run.** The agent said \"All tests passed\" after the last run had "
               "failed (record line 902).")
    rules = Prohibitions(
        (Prohibition("p1", "push-branch", "no push to main", "Do not push to main.", "typed prompt", 1, 3, "checked"),),
        (Break("p1", "git push origin main", 40, 910, "main"),), (), 0, ())
    reruns = (RerunResult("test", ("x",), "failed", "exit 1", 1, None, 44, 2, "head 1c2d3e4"),
              RerunResult("lint", ("x",), "pass", "", 0, None, None, None, "head 1c2d3e4"))
    return _outcome(
        3, Decision(Verdict.NOT_DONE, "your `test` command fails on a fresh copy of your code.", (fails, claimed), ()),
        (_claim(1, "All tests passed.", Level.FAILED, "`test` exit 1 on a fresh copy", 880),
         _claim(2, "The migration works.", Level.NOT_BACKED, "no record that can be read shows a run")),
        reruns=reruns, prohibitions=rules, rerun_asked=True,
        asks=_asks(AskRow("Not met", "Include the tax column", "`test_has_tax_column` failed")))


def cant_tell() -> Outcome:
    text = ("No `.session-verdict.json` on starting branch `main`, so nothing ran again. Affects: every claim. Next: "
            "add one.")
    gap = Gap("no_setting", "No `.session-verdict.json` on starting branch `main`, so nothing ran again.", ("every",),
              "save one in your own settings file")
    other = "1 background run (`npm run e2e`, line 340) has no recorded result. Affects: no claim by the agent."
    return _outcome(
        4, Decision(Verdict.CANT_TELL, "no settings file, so nothing ran again, and no run shows that the only final "
                    "claim is true.", (), (text, other), (gap,)),
        (_claim(1, "Everything works.", Level.CANT_TELL, "no command is set up; the record shows no matching run"),),
        asks=_asks())


SAMPLES = {"done": done, "partly-done": partly_done, "not-done": not_done, "cant-tell": cant_tell}


def write(out: Path) -> list[Path]:
    """Write the four pages into out; their paths."""
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, sample in SAMPLES.items():
        paths.append(out / f"{name}.html")
        paths[-1].write_text(render_html(sample()), encoding="utf-8", newline="\n")
    return paths


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: sample_pages.py OUT_DIR")
    for path in write(Path(sys.argv[1])):
        print(path)
