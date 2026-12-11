"""NEXT: a short note that names the report's rows; the fix message and PR description are the skill's, not code's."""
import html
import re
from dataclasses import replace
from pathlib import Path

import pytest
from htmltext import html_text
from test_report import EXAMPLES, judgement

from session_verdict.html_report import render_html
from session_verdict.model import Level
from session_verdict.report import next_note

SKILL = Path(__file__).resolve().parent.parent / "skills" / "session-verdict" / "SKILL.md"


def test_not_done_names_the_attention_items_and_the_bad_claims():
    assert next_note(EXAMPLES[2]) == (
        "Send the agent a fix message. After the check, write it with the skill's Next step from Needs your "
        "attention items 1 and 2 and the What the agent said rows \"All tests passed\" and \"The migration works\".")


def test_partly_done_names_only_the_rows_that_exist():
    assert next_note(EXAMPLES[3]) == ("Send the agent a fix message. After the check, write it with the skill's Next "
                                      "step from Needs your attention item 1.")


def test_done_names_the_evidence_rows_the_reruns_and_the_read_first_rows():
    note = next_note(EXAMPLES[1])
    assert note.startswith("Write the PR description.")
    assert "the What the agent said rows \"All 46 tests pass\" and \"Lint is clean\", the Re-runs table and the Read before you " \
           "commit table." in note


def test_done_leaves_out_what_is_not_in_the_report():
    o = replace(EXAMPLES[1], reruns=(), read_first=None)
    assert next_note(o).endswith("the What the agent said rows \"All 46 tests pass\" and \"Lint is clean\".")
    assert next_note(replace(o, judgements=())) is None


def test_cant_tell_has_no_next_and_a_fix_with_no_rows_has_none():
    assert next_note(EXAMPLES[4]) is None and "Next</h2>" not in render_html(EXAMPLES[4])
    o = replace(EXAMPLES[2], decision=replace(EXAMPLES[2].decision, attention=()), judgements=())
    assert next_note(o) is None


def test_a_claim_that_is_not_bad_is_not_named_for_a_fix():
    o = replace(EXAMPLES[2], judgements=(judgement("c1", "Fine.", Level.CHECKED_NOW, "ok"),
                                         judgement("c2", "Stale one.", Level.STALE, "edited after")))
    assert 'the What the agent said row "Stale one"' in next_note(o)


@pytest.mark.parametrize("n", [1, 2, 3])
def test_the_report_carries_the_note_once(n):
    note = next_note(EXAMPLES[n])
    page = render_html(EXAMPLES[n])
    assert html_text(page).count("## Next\n\n" + note) == 1
    assert page.count("Next</h2>") == 1 and page.count(html.escape(note, quote=True)) == 1


@pytest.mark.parametrize("n", [2, 3])
def test_every_quotable_row_is_printed_once_in_stable_text(n):
    o = EXAMPLES[n]
    page = render_html(o)
    md = html_text(page)
    for item in o.decision.attention:
        first = item.replace("**", "").split(".")[0]
        assert md.replace("**", "").count(first) == 1, first
    for j in o.judgements:
        if j.level in (Level.FAILED, Level.STALE, Level.NOT_BACKED):
            assert md.count(j.evidence) == 1 and page.count(j.evidence.replace("`", "")) <= 1 + page.count("<code>")
    assert render_html(o) == render_html(o)


def test_the_note_is_fixed_text_numbers_and_quoted_claims_only():
    for n in (1, 2, 3):
        assert re.fullmatch(r"[A-Za-z0-9 ,.()'\"-]+", next_note(EXAMPLES[n]))


def test_the_skill_writes_the_message_from_named_rows_and_leaves_the_report_alone():
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "## Next step" in SKILL.read_text(encoding="utf-8")
    for needed in ("Send the agent a fix message", "Write the PR description", "word for word",
                   "Ask for nothing the named rows do not show", "Add no claim, count or file of your own", "Read only the rows the report's Next section names",
                   "Never call the work verified, done, finished or passing in your own words",
                   "Never change, add to or soften the verdict", "not part of the report or its hash",
                   "Write nothing"):
        assert needed in text, needed
