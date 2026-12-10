"""Shared text for the demo guide: one data file (guide_text.json) rendered as HTML (guide.html) and as Markdown
(docs/demo/README.md), plus the Markdown escaping for text that came from a fixture. Imported by build_demo.py."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

DATA = json.loads((Path(__file__).resolve().parent / "guide_text.json").read_text(encoding="utf-8"))

# trusted inline markup in the data file: `code`, *italic*, [text](page). Anything else is plain text.
_INLINE = re.compile(r"(`[^`]+`|\*[^*]+\*|\[[^\]]+\]\([^)]+\))")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def inline(text: str, kind: str) -> str:
    """A data-file string as HTML (kind "html") or Markdown ("md"); a link's page gets .html or .md added."""
    out = []
    for part in _INLINE.split(text):
        if part.startswith("`") and part.endswith("`") and len(part) > 2:
            out.append(f"<code>{_esc(part[1:-1])}</code>" if kind == "html" else part)
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            out.append(f"<i>{_esc(part[1:-1])}</i>" if kind == "html" else f"*{safe(part[1:-1])}*")
        elif _LINK.fullmatch(part):
            label, page = _LINK.fullmatch(part).groups()
            out.append(f'<a href="{page}.html">{_esc(label)}</a>' if kind == "html" else f"[{safe(label)}]({page}.md)")
        else:
            out.append(_esc(part) if kind == "html" else safe(part))
    return "".join(out)


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def callout_html(item: dict) -> str:
    """One numbered callout (the number is still __N__)."""
    return (f'<article class="co" data-for="{html.escape(item["name"])}"><h3><span class="n">__N__</span>'
            f'{inline(item["title"], "html")}</h3>\n'
            f'<p><b>Shows.</b> {inline(item["shows"], "html")}</p>\n'
            f'<p><b>Evidence.</b> {inline(item["evidence"], "html")}</p>\n'
            f'<p><b>You.</b> {inline(item["you"], "html")}</p></article>')


def callout_md(item: dict) -> str:
    """The same callout as a Markdown blockquote (its number and title are the heading above it)."""
    return "\n>\n".join([f"> **Shows.** {inline(item['shows'], 'md')}",
                         f"> **Evidence.** {inline(item['evidence'], 'md')}",
                         f"> **You.** {inline(item['you'], 'md')}"])


def panels_html(panels: list[dict]) -> str:
    return "\n".join(f'<div class="panel"><h3>{inline(p["title"], "html")}</h3><p>{inline(p["text"], "html")}</p></div>'
                     for p in panels)


def panels_md(panels: list[dict]) -> str:
    return "\n\n".join(f"**{inline(p['title'], 'md')}**\n\n{inline(p['text'], 'md')}" for p in panels)


# --- Markdown escaping for text that did not come from the data file ---
_SPAN = re.compile(r"(`+)(?!`).+?(?<!`)\1(?!`)", re.DOTALL)
_RISKY = re.compile(r"\\.|[<>\[\]@]|(?i:\b(?:https?|ftp)://|\bwww\.)", re.DOTALL)
_ADDRESS = str.maketrans({":": "\\:", "/": "\\/", ".": "\\."})


def _outside(piece: str) -> str:
    def one(m: re.Match) -> str:
        token = m.group()
        if token.startswith("\\"):
            return token  # already escaped
        if token in "<>[]@":
            return "\\" + token
        return token.translate(_ADDRESS)  # a bare address cannot link

    return _RISKY.sub(one, piece)


def safe(text: str) -> str:
    """Markdown text in which a fixture string cannot make a link, an image or raw HTML: < > [ ] @ and bare web
    addresses are backslash-escaped outside code spans. Existing escapes and code spans are left as they are."""
    out, at = [], 0
    for span in _SPAN.finditer(text):
        out.append(_outside(text[at:span.start()]))
        out.append(span.group())
        at = span.end()
    out.append(_outside(text[at:]))
    return "".join(out)


def cell(text: str) -> str:
    """One value inside a Markdown table row built here: escaped, and a pipe cannot end the cell."""
    return safe(text).replace("|", "\\|")
