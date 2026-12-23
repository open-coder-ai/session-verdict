#!/usr/bin/env python3
"""Draw the README's report pictures, docs/demo/img/report.svg (838 px wide, GitHub's column) and report-narrow.svg
(358 px, a phone), from the demo report docs/demo/corners.html: its result and one sentence, its list of parts, and the
part "What you asked". Every word is read from that page, so tests/test_report_picture.py fails when it changes.

    python3 plugins/session-verdict/tools/report_picture.py     (after build_demo.py)

Real text, one unit a pixel, on whole pixels; standard library only; the SVG loads nothing from outside.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent.parent.parent / "docs" / "demo"
SANS = "Arial,'Helvetica Neue',Helvetica,sans-serif"
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
INK, WHITE, LINE, PAGE, CODE, BLUE = "#0D1626", "#FFFFFF", "#DCE3EF", "#F3F6FC", "#EEF2FA", "#2B4A80"
VERDICT, VERDICT_INK = "#FFD36B", "#2B1C00"  # the report's "Partly done" colours
TAGS = {"g-now": ("#E6F5EE", "#1E654B"), "g-none": ("#E8EDF5", "#3F4A5C")}
READ, LABEL, STEP = 15, 13, 22  # reading text, labels and counts, one line of reading text to the next

# Advance widths of Helvetica and Arial in thousandths of the size, for choosing where a line breaks.
_WIDTHS = {c: w for w, chars in (
    (191, "'"), (222, "ijl"), (278, " !,./:;I[\\]ft"), (333, "()-`r{}"), (355, '"'), (389, "*"),
    (500, "Jckszvxy"), (556, "#$0123456789?L_abdeghnopqu"), (584, "+<=>~"), (611, "FTZ"), (667, "&ABEKPSVXY"),
    (722, "CDHNRUw"), (778, "GOQ"), (833, "Mm"), (889, "%"), (944, "W"), (1015, "@")) for c in chars}


def width(text: str, size: int, bold: bool = False, mono: bool = False) -> float:
    if mono:
        return 0.61 * size * len(text)
    return sum(_WIDTHS.get(c, 600) for c in text) * size / 1000 * (1.08 if bold else 1)


def wrap(runs: list[tuple[str, bool]], room: int, size: int, bold: bool = False) -> list[list[tuple[str, bool]]]:
    """Runs of (text, is code) broken into lines no wider than `room`; a long path may break after `/`, `::` or `_`."""
    words: list[tuple[str, bool, bool]] = []  # piece, is code, a space stands before it
    spaced = False
    for text, mono in runs:
        for part in re.split(r"( +)", text):
            if not part:
                continue
            if part.isspace():
                spaced = True
                continue
            pieces = [part]
            if width(part, size, bold, mono) > room:
                pieces = re.findall(r".*?(?:::|/|_|$)", part)[:-1]
            for n, piece in enumerate(pieces):
                words.append((piece, mono, spaced and n == 0))
            spaced = False
    lines: list[list[tuple[str, bool]]] = [[]]
    used = 0.0
    for piece, mono, space in words:
        lead = " " if space and lines[-1] else ""
        wide = width(lead + piece, size, bold, mono)
        if lines[-1] and used + wide > 0.95 * room:
            lines.append([])
            lead, used, wide = "", 0.0, width(piece, size, bold, mono)
        lines[-1].append((lead + piece, mono))
        used += wide
    return lines


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def text(x: int, y: int, said: str, size: int = READ, fill: str = INK, bold: bool = False, mono: bool = False,
         extra: str = "") -> str:
    weight = ' font-weight="700"' if bold else ""
    return (f'<text x="{x}" y="{y}" font-family="{MONO if mono else SANS}" font-size="{size}" fill="{fill}"'
            f"{weight}{extra}>{esc(said)}</text>")


def block(x: int, y: int, runs: list[tuple[str, bool]], room: int, size: int = READ, step: int = STEP,
          fill: str = INK, bold: bool = False, middle: bool = False) -> tuple[str, int]:
    """Wrapped text whose first baseline is `y`; returns it and the next free baseline."""
    out = []
    anchor = ' text-anchor="middle"' if middle else ""
    weight = ' font-weight="700"' if bold else ""
    for line in wrap(runs, room, size, bold):
        spans = "".join(f'<tspan font-family="{MONO}">{esc(t)}</tspan>' if mono else esc(t) for t, mono in line)
        out.append(f'<text x="{x}" y="{y}" font-family="{SANS}" font-size="{size}" fill="{fill}"{weight}{anchor}>'
                   f"{spans}</text>")
        y += step
    return "".join(out), y


def rect(x: int, y: int, w: int, h: int, rx: int, fill: str, extra: str = "") -> str:
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}"{extra}/>'


def pill(x: int, y: int, said: str, kind: str) -> tuple[str, int]:
    """A status tag whose top is `y`; returns it and its width."""
    fill, ink = TAGS[kind]
    w = 2 * round(width(said, LABEL, bold=True) / 2) + 20
    return rect(x, y, w, 22, 11, fill) + text(x + w // 2, y + 16, said, LABEL, ink, True,
                                              extra=' text-anchor="middle"'), w


def plain(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment))


def runs_of(fragment: str) -> list[tuple[str, bool]]:
    """A piece of the page's inline HTML as runs of (text, is code)."""
    return [(plain(part), n % 2 == 1) for n, part in enumerate(re.split(r"<code>(.*?)</code>", fragment)) if part]


def _one(pattern: str, page: str) -> str:
    found = re.search(pattern, page, re.DOTALL)
    if not found:
        raise SystemExit(f"report_picture: the demo report no longer has {pattern!r}")
    return found.group(1)


def read(page: str) -> dict:
    """What the picture says, read from the report page."""
    toc = []
    for attrs, item in re.findall(r'<li class="(n\d|sub n\d|fh)">(.*?)</li>', _one(r'<ul class="toc">(.*?)</ul>', page)):
        tag = re.search(r'<span class="nw ([\w-]+)">(.*?)</span>', item)
        count = re.search(r'<span class="ct">(.*?)</span>', item)
        toc.append({"num": plain(_one(r'<span class="num">(.*?)</span>', item)),
                    "title": plain(_one(r'<span class="nt">(.*?)(?:<span class="words">.*)?</span>(?:<span class="ct">'
                                        r"|</a>|$)", item)),
                    "count": plain(count.group(1)) if count else "",
                    "tag": (tag.group(1), plain(tag.group(2))) if tag else None,
                    "head": attrs == "fh"})
    part = _one(r'<section class="view v2" id="v2"[^>]*>(.*?)</section>', page)
    rows = [{"kind": kind, "status": plain(status), "ask": plain(ask), "evidence": runs_of(evidence)}
            for kind, status, ask, evidence in re.findall(
                r'<div class="trow"><span class="tg ([\w-]+)">(.*?)</span><span class="what">(.*?)</span>'
                r'<span class="ev">(.*?)</span></div>', part)]
    return {"brand": plain(_one(r'<span class="brand">(.*?)</span>', page)),
            "kind": plain(_one(r'<span class="kind">(.*?)</span>', page)),
            "mark": plain(_one(r'<span class="vmark [^"]*"[^>]*>(.*?)</span>', page)),
            "verdict": plain(_one(r'<span class="vtag [^"]*">(.*?)</span>', page)),
            "why": runs_of(_one(r'<span class="vline"[^>]*>(.*?)</span>', page)),
            "toc": toc,
            "heading": plain(_one(r'<h2 class="th">(.*?)</h2>', part)),
            "asked": runs_of(_one(r"</h2><p>(.*?)</p>", part)),
            "rows": rows,
            "note": runs_of(_one(r"</div><p>(.*?)</p></div>", part))}


def sky(said: dict, wide: int) -> tuple[str, int]:
    """The night sky with the result and its one sentence; returns it and its height."""
    narrow = wide < 600
    half, size = wide // 2, 16 if narrow else 18
    verdict = said["verdict"].upper()
    big = 28 if narrow else 34
    across = round(width(verdict, big, bold=True)) + 48
    left = half - across // 2
    out = (rect(left, 46, 36, 36, 12, VERDICT)
           + text(left + 18, 73, said["mark"], 24, VERDICT_INK, True, extra=' text-anchor="middle"')
           + text(left + 48, 76, verdict, big, VERDICT, True))
    sentence, under = block(half, 114, said["why"], wide - (32 if narrow else 130), size, size + 7, WHITE, True, True)
    tall = under - size - 7 + 76
    rim = tall - 34
    head = (f'<defs><radialGradient id="night" gradientUnits="userSpaceOnUse" cx="0" cy="0" r="1" gradientTransform='
            f'"translate({half} {tall}) scale({wide * 4 // 5} {tall * 3 // 5})"><stop offset="0" stop-color="#2C4A84"/>'
            '<stop offset=".66" stop-color="#101C40"/><stop offset="1" stop-color="#020417"/></radialGradient>'
            '<radialGradient id="sun" gradientUnits="userSpaceOnUse" cx="0" cy="0" r="1" gradientTransform='
            f'"translate({half} {rim}) scale({wide * 7 // 20} 40)"><stop offset=".04" stop-color="#FFF9DB"/>'
            '<stop offset=".16" stop-color="#FFCD83"/><stop offset=".4" stop-color="#B77150" stop-opacity=".4"/>'
            '<stop offset=".78" stop-color="#B77150" stop-opacity="0"/></radialGradient>'
            f'<clipPath id="sky"><rect width="{wide}" height="{tall}"/></clipPath></defs>')
    ground = (rect(0, 0, wide, tall, 0, "url(#night)") + rect(0, 0, wide, tall, 0, "url(#sun)")
              + f'<ellipse cx="{half}" cy="{rim + 90}" rx="{wide * 17 // 20}" ry="90" fill="#070F29" stroke="#7AB4FF"'
              ' stroke-width="2" clip-path="url(#sky)"/>' + rect(0, 0, wide, 4, 0, VERDICT))
    brand = text(16, 28, said["brand"], 16, WHITE, True)
    kind = text(22 + round(width(said["brand"], 16, bold=True)), 28, said["kind"], LABEL, "#D0DCF2")
    return head + ground + brand + kind + out + sentence, tall


def contents(said: dict, x: int, y: int, w: int) -> tuple[str, int]:
    """The report's list of parts, with "What you asked" open; returns the card and its height."""
    out, at = [], y + 8
    for item in said["toc"]:
        lines = wrap([(item["title"], False)], w - 84, READ, item["head"])
        tall = 32 + 20 * (len(lines) - 1) + (26 if item["tag"] else 0)
        chosen = item["title"] == said["heading"]
        ink = WHITE if chosen else INK
        if chosen:
            out.append(rect(x + 8, at, w - 16, tall, 10, BLUE))
        out.append(text(x + 38, at + 21, item["num"], LABEL, ink, mono=True, extra=' text-anchor="end"'))
        for n, line in enumerate(lines):
            out.append(text(x + 46, at + 21 + 20 * n, "".join(t for t, _ in line), READ, ink, item["head"]))
        out.append(text(x + w - 16, at + 21, item["count"], LABEL, ink, mono=True, extra=' text-anchor="end"'))
        if item["tag"]:
            out.append(pill(x + 46, at + tall - 28, item["tag"][1], item["tag"][0])[0])
        at += tall
    tall = at + 8 - y
    return rect(x, y, w, tall, 16, WHITE, f' stroke="{LINE}"') + "".join(out), tall


def opened(said: dict, x: int, y: int, w: int) -> tuple[str, int]:
    """The part "What you asked"; returns the card and its height."""
    narrow = w < 450
    pad = 16 if narrow else 22
    left, inner = x + pad, w - 2 * pad
    out = [text(left, y + 34, said["heading"].upper(), LABEL, INK, True, extra=' letter-spacing="1"')]
    quote, at = block(left, y + 62, said["asked"], inner)
    out.append(quote)
    at -= 6
    column = 0 if narrow else 100
    for row in said["rows"]:
        out.append(rect(left, at, inner, 1, 0, LINE))
        tag, _ = pill(left, at + 11, row["status"], row["kind"])
        out.append(tag)
        top = at + (56 if narrow else 27)
        ask, top = block(left + column, top, [(row["ask"], False)], inner - column, bold=True)
        evidence, top = block(left + column, top + 2, row["evidence"], inner - column)
        out += [ask, evidence]
        at = top - 8
    out.append(rect(left, at, inner, 1, 0, LINE))
    note, at = block(left, at + 26, said["note"], inner)
    out.append(note)
    tall = at - STEP + 20 - y
    edge = rect(x, y + 14, 4, tall - 28, 2, BLUE)
    return rect(x, y, w, tall, 16, WHITE, f' stroke="{LINE}"') + edge + "".join(out), tall


def draw(said: dict, wide: int) -> str:
    head, under = sky(said, wide)
    top = under - 30
    if wide < 600:
        side, tall = contents(said, 8, top, wide - 16)
        main, more = opened(said, 8, top + tall + 10, wide - 16)
        height = top + tall + 10 + more + 10
    else:
        side, tall = contents(said, 12, top, 240)
        main, more = opened(said, 264, top, wide - 276)
        height = top + max(tall, more) + 14
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{wide}" height="{height}" viewBox="0 0 {wide} {height}">'
            + rect(0, 0, wide, height, 0, PAGE) + head + side + main + "</svg>\n")


def pictures(page: str) -> dict[str, str]:
    said = read(page)
    return {"report.svg": draw(said, 838), "report-narrow.svg": draw(said, 358)}


def main() -> None:
    for name, svg in pictures((DEMO / "corners.html").read_text(encoding="utf-8")).items():
        (DEMO / "img" / name).write_text(svg, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
