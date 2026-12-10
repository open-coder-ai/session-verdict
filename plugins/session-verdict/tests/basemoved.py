"""The exact verdict line and footer hints of a report whose base ref moved or could not be shown unchanged."""
import re

DONE = "# Session verdict: Done"
PARTLY = "# Session verdict: Partly done"
MOVED = ("The base's reflog shows it moved during the session (a hint only; the reflog can be rewritten). "
         "Affects: no final claim.")
UNSHOWN = ("The base's reflog could not show it unchanged during the session (a hint only; the reflog can be "
           "rewritten). Affects: no final claim.")
CHANGED = re.compile(r"Changed after the session, not judged: `\.session-verdict\.json` \(commit `[0-9a-f]{7,}`\)\. "
                     r"Affects: no final claim\.")


def assert_report(report: str, first: str, *hints: str, changed: bool = False) -> None:
    """The report's first line is exactly first, every hint shows, and the Changed-after line shows iff changed."""
    flat = " ".join(report.split())
    assert report.splitlines()[0] == first, report.splitlines()[0]
    for hint in hints:
        assert hint in flat
    assert bool(CHANGED.search(flat)) is changed
