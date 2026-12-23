"""session-verdict-report.html carries every detail report.md carried (SV-D10).

The expected content is read from report.md files that main's `check` wrote: tests/parity/*.md are the six demo
pages' report.md as main wrote them, and tests/snapshots/example*.md and no_session.md are main's report.md for the
synthetic outcomes. Nothing here is written from memory: each heading, line, list item and table cell of those files
must appear in the HTML page of the same run. The page shows them in groups, so their order is the page's own; the
cells of one row, and each line, must still sit together in one block of the page.
"""
import html
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from demo_recorded import partial_page
from test_report import EXAMPLES

from session_verdict.html_report import render_html

HERE = Path(__file__).resolve().parent
DEMO = HERE.parent.parent.parent / "docs" / "demo"
PARITY = sorted(p.stem for p in (HERE / "parity").glob("*.md"))
# headings the page names differently; "Completed" is split into what passed and what failed
RENAMED = {"Final claims": ("What it said",), "What the agent said": ("What it said",),
           "Needs your attention": ("Needs your attention", "Do this next"), "Next": ("Do this next",),
           "Completed": ("What passed", "What failed")}
INLINE = ("code", "strong")  # markup inside a line of text; every other tag ends a piece of text


class _Text(HTMLParser):
    """The visible text of a page (not its style, title or panel), block by block, and its section headings."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.headings, self.skip, self.in_h2 = [[]], [], 0, False

    def handle_starttag(self, tag, attrs):
        classes = (dict(attrs).get("class") or "").split()
        self.skip += tag in ("style", "title", "nav")
        self.in_h2 = tag == "h2"
        if {"tsec", "foot", "sky", "gold"} & set(classes):
            self.blocks.append([])
        self.blocks[-1].append("" if tag in INLINE else " ")

    def handle_endtag(self, tag):
        self.skip -= tag in ("style", "title", "nav")
        self.in_h2 = False
        self.blocks[-1].append("" if tag in INLINE else " ")

    def handle_data(self, data):
        if not self.skip:
            self.blocks[-1].append(data)
            if self.in_h2:
                self.headings.append(data)


def _norm(text):
    """Words only: Markdown escapes, backticks, quotes, ** and spacing are not content."""
    text = re.sub(r"\\(.)", r"\1", text)
    return " ".join(text.replace("`", "").replace("'", "").replace("**", "").replace("&#95;", "_").split())


def page_text(page):
    """(the text of each block, the headings)."""
    parser = _Text()
    parser.feed(page)
    return [_norm("".join(block)) for block in parser.blocks], [_norm(h) for h in parser.headings]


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


def _wanted(cell):
    # the claims section's name in the Next line moved with its heading (SV-D10 follow-up)
    cell = _norm(cell.replace("the Final claims row", "the What the agent said row"))
    # the page shows the person's request whole where main cut it
    if cell.startswith('You asked: "') and cell.endswith('..."'):
        cell = cell.removesuffix('..."')
    # the page's chip says it in plain words
    return "Seen in the session" if cell == "In session" else cell


def _capital(line):
    """A Why line as the page starts it."""
    first = line.split(" ", 1)[0]
    return line[:1].upper() + line[1:] if first.isalpha() and first.islower() else line


def check_parity(md, page):
    blocks, page_headings = page_text(page)
    headings, units = expectations(md)
    why = next(line for line in md.split("\n") if line.startswith("**Why:** ")).removeprefix("**Why:** ")
    title = html.unescape(re.search(r"<title>(.*?)</title>", page).group(1))
    assert title == headings[0]
    for heading in headings[1:]:
        count = re.search(r" \((\d+)\)$", heading)
        name = re.sub(r" \(\d+\)$", "", heading)
        names = RENAMED.get(name, (name,))
        found = [h for h in page_headings if re.sub(r" \([^()]*\)$", "", h) in names]
        assert found, f"no heading for {heading!r}"
        if count:
            assert any(h.endswith((f"({count[1]})", f"of {count[1]})")) for h in found), heading
    for unit in units:
        if unit == ["Earlier claims: 0."]:
            continue  # said only when there are some
        cells = [_wanted(cell) for cell in unit]
        if unit == [why]:
            cells = [_capital(cells[0])]
        assert any(all(cell in block for cell in cells) for block in blocks), f"missing from the page: {unit!r}"


@pytest.mark.parametrize("name", PARITY)
def test_demo_report_pages_keep_every_detail(name):
    page = partial_page() if name == "partial" else (DEMO / f"{name}.html").read_text(encoding="utf-8")
    check_parity((HERE / "parity" / f"{name}.md").read_text(encoding="utf-8"), page)


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_example_reports_keep_every_detail(n):
    check_parity((HERE / "snapshots" / f"example{n}.md").read_text(encoding="utf-8"), render_html(EXAMPLES[n]))


def test_the_expectations_are_not_empty():
    # a parser that read nothing would pass everything
    for name in PARITY:
        headings, units = expectations((HERE / "parity" / f"{name}.md").read_text(encoding="utf-8"))
        assert units and "What I could not see" in headings
    assert any(len(u) > 1 for u in expectations((HERE / "snapshots" / "example2.md").read_text())[1])
