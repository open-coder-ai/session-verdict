"""The ledger section of session-verdict-report.html: shown only when there are claim rows, and nothing else on the page changes."""
import re
from dataclasses import replace

import pytest
from test_actions import edit, ledger, sh, text
from test_report import EXAMPLES, SECRET

from session_verdict.actions import Ledger
from session_verdict.html_report import render_html
from session_verdict.model import Level
from session_verdict.report import ledger_parts


def with_ledger(n, value):
    """Example n with the ledger set."""
    return replace(EXAMPLES[n], ledger=value)


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_no_ledger_and_an_empty_ledger_leave_the_page_as_it_was(n):
    """A page with no ledger, or a ledger with no claim rows, is the page the golden snapshot holds."""
    plain = render_html(EXAMPLES[n])
    assert render_html(with_ledger(n, None)) == plain
    assert render_html(with_ledger(n, Ledger((), (), (), 0, ()))) == plain
    facts_only = ledger(sh(1, "git push"), edit(2, "/w/repo/a.py"))
    assert facts_only.facts and not facts_only.rows
    assert render_html(with_ledger(n, facts_only)) == plain


def test_a_ledger_with_claims_adds_one_section_and_changes_no_other_part():
    """The section has its title, its rows with their levels, and the counts; the rest of the page is byte for byte."""
    result = ledger(sh(1, "git push"), sh(2, "git commit", 1), text(9, "Pushed it. Committed it. Wrote notes.md."))
    page = render_html(with_ledger(2, result))
    base = render_html(EXAMPLES[2])
    assert "Actions claimed (3)" in page and "Actions claimed" not in base
    assert page.count('<h2 class="th">') == base.count('<h2 class="th">') + 1
    # the panel counts what a view holds: that count is part of the section, so it is taken out of both pages here
    counted = re.compile(r'<span class="ct">\d+</span>')
    added = re.compile(r'^<div class="tsec"><h2 class="th">Actions claimed.*\n', re.MULTILINE)
    assert counted.sub("", added.sub("", page)) == counted.sub("", base)
    for want in ("Seen in the session", "Failed", "Can&#x27;t tell", "1 matched, 1 failed, 1 can&#x27;t tell",
                 "They do not change the verdict", "not counted as missing"):
        assert want in page


def test_the_section_sits_after_what_the_agent_said_and_before_the_re_runs():
    """The fixed order of the sections puts it between the claims and the re-runs."""
    page = render_html(with_ledger(3, ledger(sh(1, "git push"), text(9, "Pushed it."))))
    order = [page.index(f'<h2 class="th">{t}') for t in ("What it said", "Actions claimed", "Checks run again")]
    assert order == sorted(order)


def test_the_section_never_says_not_backed_and_never_moves_the_verdict():
    """Rows are In session, Failed or Can't tell; the verdict box is the same with and without the ledger."""
    result = ledger(sh(1, "git push", 1), text(9, "Pushed it. Wrote a.md. Opened PR 3."))
    assert {r.level for r in result.rows} <= {Level.IN_SESSION, Level.FAILED, Level.CANT_TELL}
    rows, tail = ledger_parts(result)
    assert not any("Not backed" in line for line in tail) and all(level != "Not backed" for level, _, _ in rows)
    for n in EXAMPLES:
        page, base = render_html(with_ledger(n, result)), render_html(EXAMPLES[n])
        header = re.compile(r"<header.*?</header>", re.DOTALL)
        assert header.search(page).group(0) == header.search(base).group(0)


def test_scripts_and_unread_text_are_named_in_the_section():
    """The count of scripts run and each wrapper that could not be read are shown, so a gap is never read as clean."""
    result = ledger(sh(1, "python3 do.py"), sh(2, "bash -c 'x \"y'"), text(9, "Pushed it."))
    _, tail = ledger_parts(result)
    assert any("1 shell line ran a script" in line for line in tail)
    assert any(line.startswith("Not read: line 2") for line in tail)


SHELL_FN = "line 86: 'run' is a shell function this text defines that runs its arguments, and is not read"


def test_a_repeated_not_read_line_is_printed_once_with_its_count():
    """A line a script repeats (the same shell function run twelve times) is one "Not read" line, marked with its count."""
    base = ledger(sh(1, "python3 do.py"), text(9, "Pushed it."))
    repeated = replace(base, unread=(SHELL_FN,) * 12 + ("line 7: another one",))
    _, tail = ledger_parts(repeated)
    not_read = [line for line in tail if line.startswith("Not read:")]
    assert not_read == [f"Not read: {SHELL_FN}. (12 times)", "Not read: line 7: another one."]


def test_text_in_a_claim_is_redacted_and_escaped():
    """A secret or markup in a claimed sentence cannot reach the page as written."""
    page = render_html(with_ledger(2, ledger(text(9, f"Wrote <b>x</b> {SECRET} docs/a.md."))))
    assert "Actions claimed (1)" in page
    assert SECRET not in page and "<b>x</b>" not in page
