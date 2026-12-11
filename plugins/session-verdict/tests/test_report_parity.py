"""report.html carries every detail report.md carried (SV-D10).

The expected content is read from report.md files that main's `check` wrote: tests/parity/*.md are the six demo
pages' report.md as main wrote them, and tests/snapshots/example*.md and no_session.md are main's report.md for the
synthetic outcomes. Nothing here is written from memory: each heading, line, list item and table cell of those files
must appear, in order, in the HTML page of the same run.
"""
import html
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from test_report import EXAMPLES

from session_verdict.html_report import render_html

HERE = Path(__file__).resolve().parent
DEMO = HERE.parent.parent.parent / "docs" / "demo"
PARITY = sorted(p.stem for p in (HERE / "parity").glob("*.md"))
# the one heading the HTML names differently; its count is kept
RENAMED = {"Final claims": "What the agent said"}
INLINE = ("code", "strong")  # markup inside a line of text; every other tag ends a piece of text
RAIL = "How strong is the evidence"


class _Text(HTMLParser):
    """The visible text of a page (not its style or title) and its section headings."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.headings, self.skip, self.in_h2 = [], [], 0, False

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("style", "title")
        self.in_h2 = tag == "h2"
        self.parts.append("" if tag in INLINE else " ")

    def handle_endtag(self, tag):
        self.skip -= tag in ("style", "title")
        self.in_h2 = False
        self.parts.append("" if tag in INLINE else " ")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)
            if self.in_h2:
                self.headings.append(data)


def _norm(text):
    """Words only: Markdown escapes, backticks, quotes, ** and spacing are not content."""
    text = re.sub(r"\\(.)", r"\1", text)
    return " ".join(text.replace("`", "").replace("'", "").replace("**", "").replace("&#95;", "_").split())


def page_text(page):
    parser = _Text()
    parser.feed(page)
    return _norm("".join(parser.parts)), [_norm(h) for h in parser.headings]


def _cells(row):
    return [c.strip() for c in re.split(r"(?<!\\)\|", row.strip()[1:-1])]


def expectations(md):
    """(headings, units): every ## heading, then each line, list item, paragraph and table cell group in order."""
    head, _, footer = md.rpartition("\n---\n")
    headings, units = [], []
    for block in head.split("\n\n"):
        lines = block.split("\n")
        if block.startswith("# Session verdict: "):
            # the page's title is the whole line; its body shows the verdict word first
            units.append([block.removeprefix("# Session verdict: ")])
            headings.append(block.removeprefix("# "))
        elif block.startswith("**Why:** "):
            units.append([block.removeprefix("**Why:** ")])
        elif block.startswith("## "):
            headings.append(block.removeprefix("## "))
        elif lines[0].startswith("| "):
            units += [_cells(line) for line in lines[2:]]
        elif re.match(r"(\d+\. |- )", lines[0]):
            item = None
            for line in lines:
                if re.match(r"(\d+\. |- )", line):
                    item = [re.sub(r"^(\d+\. |- )", "", line)]
                    units.append(item)
                else:
                    item[0] += " " + line.strip()
        else:
            units.append([" ".join(line.strip() for line in lines)])
    units += [[line] for line in footer.strip().split("\n")]
    return headings, units


def check_parity(md, page):
    text, page_headings = page_text(page)
    headings, units = expectations(md)
    want = [RENAMED.get(re.sub(r" \(\d+\)$", "", h), re.sub(r" \(\d+\)$", "", h)) + (
        re.search(r" \(\d+\)$", h).group() if re.search(r" \(\d+\)$", h) else "") for h in headings]
    # the page also prints the key to the levels beside the report; that is added, not instead of anything
    title = html.unescape(re.search(r"<title>(.*?)</title>", page).group(1))
    assert [title] + [h for h in page_headings if h != RAIL] == want
    at = 0
    for unit in units:
        for cell in unit:
            # the claims section's name in the Next line moved with its heading (SV-D10 follow-up)
            cell = cell.replace("the Final claims row", "the What the agent said row")
            found = text.find(_norm(cell), at)
            assert found >= 0, f"missing from the page, in order: {cell!r}"
            at = found + len(_norm(cell))


@pytest.mark.parametrize("name", PARITY)
def test_demo_report_pages_keep_every_detail(name):
    check_parity((HERE / "parity" / f"{name}.md").read_text(encoding="utf-8"),
                 (DEMO / f"{name}.html").read_text(encoding="utf-8"))


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_example_reports_keep_every_detail(n):
    check_parity((HERE / "snapshots" / f"example{n}.md").read_text(encoding="utf-8"), render_html(EXAMPLES[n]))


def test_the_expectations_are_not_empty():
    # a parser that read nothing would pass everything
    for name in PARITY:
        headings, units = expectations((HERE / "parity" / f"{name}.md").read_text(encoding="utf-8"))
        assert units and "What I could not see" in headings
    assert any(len(u) > 1 for u in expectations((HERE / "snapshots" / "example2.md").read_text())[1])
