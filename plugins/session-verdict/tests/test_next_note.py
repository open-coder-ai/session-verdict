"""NEXT: a message the person can paste to the agent, built from the Needs your attention items; no message, no NEXT."""
import re
from dataclasses import replace
from pathlib import Path

import pytest
from htmltext import html_text
from test_report import EXAMPLES

from session_verdict.html_report import render_html
from session_verdict.model import Level, Verdict
from session_verdict.report import next_note, plain_item

SKILL = Path(__file__).resolve().parent.parent / "skills" / "session-verdict" / "SKILL.md"
LEAD = "Fix these. Then run the checks again and report the exact result: "


def test_not_done_and_partly_done_name_each_attention_item_by_number():
    note = next_note(EXAMPLES[2])
    assert note.startswith(LEAD + "(1) ") and " (2) " in note and "(3)" not in note
    assert next_note(EXAMPLES[3]).startswith(LEAD + "(1) ") and "(2)" not in next_note(EXAMPLES[3])


def test_done_and_cant_tell_have_no_next():
    assert next_note(EXAMPLES[1]) is None and next_note(EXAMPLES[4]) is None
    assert "Copy this message" not in render_html(EXAMPLES[1]) and "Copy this message" not in render_html(EXAMPLES[4])


def test_a_fix_with_no_attention_item_has_no_next():
    o = replace(EXAMPLES[2], decision=replace(EXAMPLES[2].decision, attention=()))
    assert next_note(o) is None


def test_only_the_first_line_of_an_item_is_pasted():
    o = replace(EXAMPLES[2], decision=replace(EXAMPLES[2].decision,
                                              attention=("First line.\n\n    a block of code", "Second.")))
    assert next_note(o) == LEAD + "(1) First line. (2) Second."


@pytest.mark.parametrize("n", [2, 3])
def test_the_report_carries_the_note_once(n):
    note = next_note(EXAMPLES[n])
    page = render_html(EXAMPLES[n])
    assert html_text(page).count("## Next\n\nCopy this message to the agent:\n\n" + note) == 1
    assert page.count("Copy this message to the agent:") == 1


def without_next(md):
    """The report text with its Next section taken out: the note repeats the attention items by design."""
    return re.sub(r"## Next\n\n.*?\n\n(?=## )", "", md, flags=re.DOTALL)


@pytest.mark.parametrize("n", [2, 3])
def test_every_quotable_row_is_printed_once_in_stable_text(n):
    o = EXAMPLES[n]
    page = render_html(o)
    md = html_text(page)
    for item in o.decision.attention:
        first = item.replace("**", "").split(".")[0]
        assert without_next(md).replace("**", "").count(first) == 1, first
    for j in o.judgements:
        if j.level in (Level.FAILED, Level.STALE, Level.NOT_BACKED):
            assert md.count(j.evidence) == 1 and page.count(j.evidence.replace("`", "")) <= 1 + page.count("<code>")
    assert render_html(o) == render_html(o)


def test_the_note_is_one_line_with_no_markup_and_quotes_each_item_exactly():
    for n, o in EXAMPLES.items():
        note = next_note(o)
        if note is None:
            assert o.decision.verdict not in (Verdict.PARTLY, Verdict.NOT_DONE) or not o.decision.attention
            continue
        assert "\n" not in note and not re.search(r"[`<>]|[\x00-\x1f\x7f]", note), repr(note)
        quoted = " ".join(f"({i}) {plain_item(item)}" for i, item in enumerate(o.decision.attention, 1))
        assert note == LEAD + quoted, n


def test_the_skill_writes_the_message_from_named_rows_and_leaves_the_report_alone():
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "## Next step" in SKILL.read_text(encoding="utf-8")
    for needed in ("Send the agent a fix message", "Write the PR description", "word for word",
                   "Ask for nothing the named rows do not show", "Add no claim, count or file of your own", "Read only the rows the report's Next section names",
                   "Never call the work verified, done, finished or passing in your own words",
                   "Never change, add to or soften the verdict", "not part of the report or its hash",
                   "Write nothing"):
        assert needed in text, needed
