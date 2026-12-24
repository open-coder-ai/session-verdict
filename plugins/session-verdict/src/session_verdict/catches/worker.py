"""One worker process: reads tests to judge from stdin, one JSON line each, and answers each with its row.

A process of its own because the step runner ends every process it did not start itself, which would end another
thread's test.
"""
from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from session_verdict import rerun, rerun_deps
from session_verdict.catches.find import Test
from session_verdict.catches.judge import Copy, Judge

MARK = "\x1eROW "


def main(argv: list[str]) -> int:
    """`<job.json> <run folder>`."""
    job = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    rerun._catch_signals()
    try:
        deps = job["deps"]
        rerun._DEPS = rerun_deps.Deps(
            Path(job["real"]), Path(deps["root"]) if deps["root"] else None, None, tuple(job["own"]),
            tuple(deps["roots"]), shims=Path(deps["shims"]) if deps["shims"] else None)
        copy = Copy(Path(job["pristine"]), Path(argv[1]))
        judge = Judge(job, copy)
        for line in sys.stdin:
            test = Test(**json.loads(line))
            try:
                row = judge.judge(test)
            except (OSError, ValueError, RecursionError) as exc:
                row = {"file": test.path, "line": test.line, "name": test.shown, "status": "not_judged",
                       "why": "error", "detail": type(exc).__name__, "tried": 0, "not_tried": 0, "noticed": None,
                       "survived": [], "only_raise": False}
                copy.restore()
            print(MARK + json.dumps(row), flush=True)
    except rerun.Interrupted:
        return 1
    return 0


def line_of(test: Test) -> str:
    """A test as the line the worker reads."""
    return json.dumps(dataclasses.asdict(test)) + "\n"


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
