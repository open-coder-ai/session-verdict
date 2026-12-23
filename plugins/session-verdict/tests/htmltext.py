"""The text of a written session-verdict-report.html, laid out like the Markdown report main used to write, for tests that read what
the report says.

The page is read back into the same line layout: `# Session verdict: <verdict>`, `**Why:** <reason>`, a `## <heading>`
per section with its list items, table rows (`| a | b |`) and paragraphs, a `---` line, then the footer lines. A code
span is shown in backticks. Nothing is escaped for Markdown: a value is shown as the page shows it. The sections come in
the page's order. Each claim has its own "What it said (n of N)" section, and a claim's evidence and its speaker are two
cells here (the page joins them with a dot). The panel, the step in the gold box and the key to the levels are left out.
The attention item the box shows is read as the first of "Needs your attention", and its message as "Next".
"""
from __future__ import annotations

import html
import re
from pathlib import Path

_ROW_COLUMNS = {"What you asked": ("Status", "Ask", "Evidence"),
                "What it said": ("Level", "Claim", "Evidence", "Said by"),
                "Read before you commit": ("Risk", "File", "Why"),
                "Actions claimed": ("Level", "Action", "Evidence"),
                "Your rules": ("Status", "Prohibition", "Evidence"),
                "Rules of yours that were broken": ("Status", "Prohibition", "Evidence")}
_BLOCK = re.compile(r"<(ol|ul)(?: class=\"facts\")?>(.*?)</\1>|<table>(.*?)</table>|((?:<div class=\"trow\">.*?</div>)+)"
                    r"|<p(?: class=\"lv\")?>(.*?)</p>",
                    re.DOTALL)


def _inline(raw: str) -> str:
    """One piece of the page's inline HTML as text: <code> as backticks, <strong> as **, entities decoded."""
    raw = re.sub(r"<code>(.*?)</code>", lambda m: f"`{m.group(1)}`", raw, flags=re.DOTALL)
    raw = re.sub(r"</?strong>", "**", raw.replace("<br>", "\n"))
    return html.unescape(re.sub(r"<[^>]+>", "", raw))


def _table(header, rows) -> str:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    return "\n".join(lines + ["| " + " | ".join(row) + " |" for row in rows])


def _body(name: str, body: str) -> str:
    out = []
    for m in _BLOCK.finditer(body):
        if m.group(1):
            lines = []
            for n, item in enumerate(re.findall(r"<li[^>]*>(.*?)</li>", m.group(2), re.DOTALL), 1):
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
                if name == "What it said":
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
    tag = re.search(r'<span class="vtag [^"]*">(.*?)</span><span class="vline"[^>]*>(.*?)</span>', body)
    parts = [f"# Session verdict: {_inline(tag.group(1))}", f"**Why:** {_inline(tag.group(2))}"]
    gold = re.search(r'<section class="gold">.*?</section>', body, re.DOTALL)
    boxed = re.search(r'<p class="why">(.*?)</p>', gold.group(0), re.DOTALL) if gold else None
    message = re.search(r'<details class="more msg"><summary>.*?</summary>(.*?)</details>', gold.group(0), re.DOTALL) \
        if gold else None
    attention = [f"1. {_inline(boxed.group(1))}"] if boxed else []
    claims, rows, rest = None, [], []
    for m in re.finditer(r'^<div class="tsec"[^>]*><h2 class="th">(.*?)</h2>(.*?)</div>$', body, re.MULTILINE | re.DOTALL):
        heading = _inline(m.group(1))
        name = re.sub(r" \([^()]*\)$", "", heading)
        if name == "Needs your attention" and attention:
            listed = re.findall(r"<li>(.*?)</li>", m.group(2), re.DOTALL)
            attention += [f"{n}. {_inline(item)}" for n, item in enumerate(listed, 2)]
            continue
        if name != "What it said":
            parts.append(f"## {heading}\n\n" + _body(name, m.group(2)))
            continue
        # the claims' sections are one section here: one table, then whatever else they say
        total = re.search(r"(\d+)\)$", heading).group(1)
        if claims is None:
            claims = len(parts)
            parts.append(f"## What it said ({total})")
        for block in _body(name, m.group(2)).split("\n\n"):
            (rows if block.startswith("| Level |") else rest).append(block)
    if claims is not None:
        table = rows[0].split("\n")[:2] + [line for block in rows for line in block.split("\n")[2:]]
        parts[claims] += "\n\n" + "\n\n".join(["\n".join(table), *rest])
    if attention:
        parts.insert(2, "## Needs your attention\n\n" + "\n".join(attention))
    if message:  # before the last section, so that what was not seen still ends the report
        last = max((i for i, part in enumerate(parts) if part.startswith("## ")), default=len(parts))
        parts.insert(last, "## Next\n\n" + _body("Next", message.group(1)))
    foot = re.search(r'<div class="foot">(.*?)\n</div>', body, re.DOTALL).group(1)
    parts.append("---\n" + "\n".join(_inline(line) for line in re.findall(r"<div>(.*?)</div>", foot)))
    return "\n\n".join(parts) + "\n"


def report_text(path: Path) -> str:
    """The text of the session-verdict-report.html file at path."""
    return html_text(Path(path).read_text(encoding="utf-8"))
