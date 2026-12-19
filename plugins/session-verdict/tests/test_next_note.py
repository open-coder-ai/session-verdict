"""NEXT: a message the person can paste to the agent, built from the Needs your attention items; no message, no NEXT."""
from dataclasses import replace
from pathlib import Path

import pytest
from htmltext import html_text
from test_report import EXAMPLES, judgement

from session_verdict.html_report import render_html
from session_verdict.model import Level
from session_verdict.report import next_note

SKILL = Path(__file__).resolve().parent.parent / "skills" / "session-verdict" / "SKILL.md"
LEAD = "Fix these, then re-run the checks and report the exact result: "


def test_not_done_and_partly_done_name_each_attention_item_by_number():
    note = next_note(EXAMPLES[2])
    assert note.startswith(LEAD + "(1) ") and " (2) " in note and "(3)" not in note
    assert next_note(EXAMPLES[3]).startswith(LEAD + "(1) ") and "(2)" not in next_note(EXAMPLES[3])


def test_done_and_cant_tell_have_no_next():
    assert next_note(EXAMPLES[1]) is None and next_note(EXAMPLES[4]) is None
    assert "Next</h2>" not in render_html(EXAMPLES[1]) and "Next</h2>" not in render_html(EXAMPLES[4])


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
    assert html_text(page).count("## Next\n\n" + note) == 1
    assert page.count("Next</h2>") == 1


def test_the_note_is_one_line():
    for n in (2, 3):
        assert "\n" not in next_note(EXAMPLES[n])


def test_the_skill_writes_the_message_from_named_rows_and_leaves_the_report_alone():
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "## Next step" in SKILL.read_text(encoding="utf-8")
    for needed in ("Send the agent a fix message", "Write the PR description", "word for word",
                   "Ask for nothing the named rows do not show", "Add no claim, count or file of your own", "Read only the rows the report's Next section names",
                   "Never call the work verified, done, finished or passing in your own words",
                   "Never change, add to or soften the verdict", "not part of the report or its hash",
                   "Write nothing"):
        assert needed in text, needed
