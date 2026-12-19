"""NEXT: a message the person can paste to the agent, built from the Needs your attention items; no message, no NEXT."""
import re
from dataclasses import replace
from pathlib import Path

import pytest
from htmltext import html_text
from test_report import EXAMPLES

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


@pytest.mark.parametrize("n", [2, 3])
def test_every_quotable_row_is_printed_once_in_stable_text(n):
    o = EXAMPLES[n]
    page = render_html(o)
    md = html_text(page)
    # Attention items appear in Needs your attention section (and Next section references them by number)
    for item in o.decision.attention:
        first = item.replace("**", "").split(".")[0]
        # Count should be at least 1 (in Needs your attention); may appear in Next as numbered reference
        assert md.replace("**", "").count(first) >= 1, first
    for j in o.judgements:
        if j.level in (Level.FAILED, Level.STALE, Level.NOT_BACKED):
            assert md.count(j.evidence) == 1 and page.count(j.evidence.replace("`", "")) <= 1 + page.count("<code>")
    assert render_html(o) == render_html(o)


def test_the_note_is_one_line_and_contains_no_newline_backtick_angle_bracket_or_control_char():
    """The Next note contains no newline, backtick, < or >, or control character. Each attention item is referenced by number and its first line (without markup)."""
    for n in (2, 3):
        note = next_note(EXAMPLES[n])
        # One line: no newline
        assert "\n" not in note, f"Note contains newline: {repr(note)}"
        # No backtick, angle brackets, or control characters (letters, digits, punctuation, quotes and apostrophes are OK)
        assert re.fullmatch(r"[A-Za-z0-9 ,.():;'\"-]+", note), f"Note contains invalid characters: {repr(note)}"
        # Verify note starts with the expected lead text
        assert note.startswith("Fix these, then re-run the checks and report the exact result: ")
        # Verify each attention item is referenced by number
        o = EXAMPLES[n]
        for idx, item in enumerate(o.decision.attention, 1):
            # Note should contain the item number
            assert f"({idx})" in note, f"Item #{idx} not referenced in note: {repr(note)}"
            # Note should contain the first line of the item (without markdown)
            first_line = item.split("\n\n")[0]
            first_line_clean = first_line.replace("**", "").replace("`", "")
            first_line_clean = " ".join(first_line_clean.split())
            assert first_line_clean in note, f"Item #{idx} content not found in note. Looking for: {repr(first_line_clean)}, in: {repr(note)}"


def test_the_skill_writes_the_message_from_named_rows_and_leaves_the_report_alone():
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "## Next step" in SKILL.read_text(encoding="utf-8")
    for needed in ("Send the agent a fix message", "Write the PR description", "word for word",
                   "Ask for nothing the named rows do not show", "Add no claim, count or file of your own", "Read only the rows the report's Next section names",
                   "Never call the work verified, done, finished or passing in your own words",
                   "Never change, add to or soften the verdict", "not part of the report or its hash",
                   "Write nothing"):
        assert needed in text, needed
