"""Outcomes beyond the four examples, each one a section layout or footer the examples do not reach.

Their report.md, as main's renderer wrote it, is kept in tests/parity/variants/<name>.md (written once from main by
`PYTHONPATH=<main>/src:tests python tests/variants.py <main>/plugins/session-verdict/tests/parity/variants`); the
parity test checks that session-verdict-report.html keeps every detail of it.
"""
from dataclasses import replace

from test_report import EXAMPLES, rr

from session_verdict.model import Mismatch
from session_verdict.risk import ReadFirst, Row

_MISMATCHES = (Mismatch("b7e2c3d4", "Tests pass.", "never ran", 12, True),
               Mismatch("child:session_01KXABCD", "Works.", "`npm test` exit 1", 30, False))
_RANKED = (Row("HIGH", "we<b>ird`.py", "Database <change>"), Row("LOW", "only.py", "Documentation"))


def variants():
    """name -> Outcome."""
    quiet = replace(EXAMPLES[4], judgements=(), decision=replace(EXAMPLES[4].decision, could_not_see=(), attention=()))
    return {
        "other-subagent-rows": replace(EXAMPLES[3], mismatches=_MISMATCHES, subagent_count=2),
        "one-subagent-mismatching": replace(EXAMPLES[3], subagent_count=1),
        "two-reruns": replace(EXAMPLES[1], reruns=(rr("test", "failed", "exit 1", exit_code=1, failed=3),
                                                   rr("t", "could_not_run", "no copy", exit_code=None, checked=""))),
        "example1": EXAMPLES[1],
        "example4": EXAMPLES[4],
        "nothing-to-say": quiet,
        "ranked-files": replace(EXAMPLES[4], read_first=ReadFirst(_RANKED)),
        "ranked-files-with-note": replace(EXAMPLES[4], read_first=ReadFirst(_RANKED[1:], "n")),
        "transcript-file": replace(EXAMPLES[1], facts=replace(EXAMPLES[1].facts, read_from="/x/dir<b>/abc`d`.jsonl")),
    }


if __name__ == "__main__":
    import sys
    from pathlib import Path

    from session_verdict.report import render  # main's renderer; this script is run against main only

    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    for name, outcome in variants().items():
        (out / f"{name}.md").write_text(render(outcome), encoding="utf-8")
