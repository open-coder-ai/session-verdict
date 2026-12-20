"""The text of a written report.html, laid out like the Markdown report main used to write, for tests that read what
the report says.

The page is read back into the same line layout: `# Session verdict: <verdict>`, `**Why:** <reason>`, a `## <heading>`
per section with its list items, table rows (`| a | b |`) and paragraphs, a `---` line, then the footer lines. A code
span is shown in backticks. Nothing is escaped for Markdown: a value is shown as the page shows it. The page's claims
section is headed "What the agent said (N)", not "Final claims (N)", and a claim's evidence and its speaker are two
cells here (the page joins them with a dot). The rail beside the report is left out.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

_ROW_COLUMNS = {"What you asked": ("Status", "Ask", "Evidence"),
                "What the agent said": ("Level", "Claim", "Evidence", "Said by"),
                "Read before you commit": ("Risk", "File", "Why"),
                "Actions claimed": ("Level", "Action", "Evidence"),
                "Prohibitions": ("Status", "Prohibition", "Evidence")}
_BLOCK = re.compile(r"<(ol|ul)>(.*?)</\1>|<table>(.*?)</table>|((?:<div class=\"trow\">.*?</div>)+)|<p>(.*?)</p>",
                    re.DOTALL)


def _inline(raw: str) -> str:
    """One piece of the page's inline HTML as text: <code> as backticks, <strong> as **, entities decoded."""
    raw = re.sub(r"<code>(.*?)</code>", lambda m: f"`{m.group(1)}`", raw, flags=re.DOTALL)
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</?strong>", "**", raw)))


def _table(header, rows) -> str:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    return "\n".join(lines + ["| " + " | ".join(row) + " |" for row in rows])


def _body(name: str, body: str) -> str:
    out = []
    for m in _BLOCK.finditer(body):
        if m.group(1):
            lines = []
            for n, item in enumerate(re.findall(r"<li>(.*?)</li>", m.group(2), re.DOTALL), 1):
                text, _, block = item.partition("<pre>")
                mark = f"{n}. " if m.group(1) == "ol" else "- "
                lines.append(mark + _inline(text) + (
                    "\n\n" + "\n".join("    " + line for line in _inline(block.removesuffix("</pre>")).split("\n"))
                    if block else ""))
            out.append("\n".join(lines))
        elif m.group(3):
            head = [_inline(h) for h in re.findall(r"<th>(.*?)</th>", m.group(3), re.DOTALL)]
            rows = [[_inline(c) for c in re.findall(r"<td>(.*?)</td>", row, re.DOTALL)]
                    for row in re.findall(r"<tr>(.*?)</tr>", m.group(3).split("</thead>")[1], re.DOTALL)]
            out.append(_table(head, rows))
        elif m.group(4):
            rows = []
            for row in re.findall(r'<div class="trow">(.*?)</div>', m.group(4), re.DOTALL):
                cells = [_inline(c) for c in re.findall(r"<span[^>]*>(.*?)</span>", row, re.DOTALL)]
                if name == "What the agent said":
                    evidence, _, said_by = cells[2].rpartition(" · ")
                    cells[2:] = [evidence, said_by]
                rows.append(cells)
            out.append(_table(_ROW_COLUMNS[name], rows))
        else:
            out.append(_inline(m.group(5)))
    return "\n\n".join(out)


def html_text(page: str) -> str:
    """The report page as text in the layout described above."""
    body = page[page.index('<div class="verdict">'):page.index("</main>")]
    tag = re.search(r'<span class="vtag [^"]*">(.*?)</span><span class="vline">(.*?)</span>', body)
    parts = [f"# Session verdict: {_inline(tag.group(1))}", f"**Why:** {_inline(tag.group(2))}"]
    for m in re.finditer(r'<div class="tsec"[^>]*><h2 class="th">(.*?)</h2>(.*?)</div>(?=\n<div class="(?:tsec|foot)")',
                         body, re.DOTALL):
        heading = _inline(m.group(1))
        parts.append(f"## {heading}\n\n" + _body(re.sub(r" \(\d+\)$", "", heading), m.group(2)))
    foot = re.search(r'<div class="foot">(.*?)\n</div>', body, re.DOTALL).group(1)
    parts.append("---\n" + "\n".join(_inline(line) for line in re.findall(r"<div>(.*?)</div>", foot)))
    return "\n\n".join(parts) + "\n"


def report_text(path: Path) -> str:
    """The text of the report.html file at path."""
    return html_text(Path(path).read_text(encoding="utf-8"))
