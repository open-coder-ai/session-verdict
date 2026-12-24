#!/usr/bin/env python3
"""Regenerate docs/demo/: run the real `check` command on four small demo sessions and copy each report.
The guide page (guide.html) is one of those reports with a numbered callout beside each section, from tools/guide.html.
README.md tells the same walkthrough in Markdown, since GitHub shows an HTML file as source; it is made from the page.

    python3 plugins/session-verdict/tools/build_demo.py [OUT_DIR]     (default: docs/demo)

Nothing under docs/demo/ except README text is written by hand. Each scenario builds a throwaway git repo and a
synthetic session transcript with the test helpers (fixed clock, fixed ids, fixed git identity), runs the tool the
way a user does, and keeps the report page. The same inputs give the same bytes, which tests/test_demo_page.py checks.
"""
from __future__ import annotations

import contextlib
import html
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tests"))
sys.path.insert(0, str(HERE.parent / "src"))

import demo_text
from gitfix import commit_all, make_repo, sha, write

from session_verdict import __version__, cli
from session_verdict.cli import check

SRC = HERE.parent / "src" / "session_verdict"
FIXTURES = HERE.parent / "tests" / "fixtures" / "sessions"
TEST = ["python3", "-m", "pytest", "-v", "-p", "no:cacheprovider"]
LINT = ["python3", "-c", "print('lint: ok')"]
# what the agent listed as the user's asks in asks.json for each scenario (the lists tests/test_asks_fixtures.py checks,
# except that partial's last ask cites no test: no test of the fixture is about `filters`, and the agent that wrote the
# list had none to cite, so the page says Not shown instead of Met by a test that is about the tax column)
ASKS = {
    "corners": [{"ask": "Retry with exponential backoff", "test": "tests/test_sender.py::test_backoff_delays"},
                {"ask": "At most 5 attempts", "test": "tests/test_sender.py::test_max_attempts"},
                {"ask": "Never retry a 4xx"}],
    "partial": [{"ask": "CSV export of the invoices table", "test": "tests/test_export.py::test_downloads_a_csv"},
                {"ask": "Include the tax column", "test": "tests/test_export.py::test_has_tax_column"},
                {"ask": "Export only rows matching the `filters`"}],
    "done": [{"ask": "--json prints one object per finding", "test": "tests/test_cli.py::test_one_object_per_finding"},
             {"ask": "Exit codes do not change", "test": "tests/test_cli.py::test_exit_codes"}],
}
FAILS = ["python3", "-c", "import sys; sys.exit(1)"]
SPLIT = ("All tests pass and the integration tests pass.", "All tests pass. The integration tests pass.")
# page name -> (fixture folder under tests/fixtures/sessions/, the commands its setting file runs, a wording change
# in the agent's final message or None).
UNBACKED = ("and they pass.", "and they pass. Lint is clean.")  # a claim no run in the session backs
SCENARIOS = {
    "done": ("done", {"test": TEST, "lint": LINT}, None),
    "partial": ("partial", {"test": TEST}, UNBACKED),
    "corners": ("corners", {"test": TEST}, None),
    "corners-stale": ("corners", {"lint": LINT}, SPLIT),
    "partial-rerun-fails": ("partial", {"test": FAILS}, None),
    "nosession": ("nosession", {"test": TEST}, None),
}
# variants whose work leaves out the corners fixture's skip mark: a skipped test caps the verdict by itself
WITHOUT_SKIP = {"corners-stale"}
# one line on each synthetic variant, shown on the index
VARIANTS = {
    "partial": "synthetic: the partial session with one more claim in the final message, a lint run that never "
               "happened, to show Partly done.",
    "corners-stale": "synthetic: the corners session with only a lint command to re-run and its claim split in two, "
                     "to show Partly done.",
    "partial-rerun-fails": "synthetic: the partial session with its test command replaced by one that always fails, "
                           "to show Not done.",
}


def _forms(path: str) -> list[str]:
    """Every way the report can spell a path: raw, HTML-escaped, and with a double underscore written `_&#95;`
    (html_report._text does that last), longest first so a form never half-matches another."""
    forms = set()
    for base in (path, html.escape(path), html.escape(path, quote=True)):
        forms |= {base, base.replace("__", "_&#95;"), base.replace("_", "&#95;")}
    return sorted(forms, key=len, reverse=True)


def _shorten(text: str, tmp: Path, raw: Path | None = None) -> str:
    """Drop the throwaway folder's random name; its shape stays (the README shows the same shortening)."""
    # macOS: the temp folder is reached through a symlink (/var -> /private/var), and the tool may print either path
    for path in sorted({str(tmp), str(tmp.resolve()), str(raw or tmp)}, key=len, reverse=True):
        for form in _forms(path):
            text = text.replace(form, "\u2026")
    if os.name == "nt":
        # Windows spells the same folder several ways (the 8.3 short name RUNNER~1, any case, `/` for `\\`, the home folder
        # as `~`): drop any path that ends in the throwaway folder's name, starting at a drive, a `~` or the start of a word
        piece = r"(?:[^\s\"'<>&]|&#95;|&amp;)"
        start = r"(?:[A-Za-z]:|~|(?:^|(?<=[\s>;\"'])))"
        for name in _forms(tmp.name):
            text = re.sub(start + piece + "*?" + re.escape(name), "\u2026", text, flags=re.IGNORECASE | re.MULTILINE)
        # what follows the dropped folder is a path too; print it with `/` as POSIX does, so the pages are the same bytes
        text = re.sub("\u2026(" + piece + "*)", lambda m: "\u2026" + re.sub(r"\\+", "/", m.group(1)), text)
    # a release number would make every committed page stale, or red in CI, at each release
    text = text.replace(f"Made by Session verdict {__version__}", "Made by Session verdict (demo build)")
    for form in (tmp.name, html.escape(tmp.name)):
        if form in text:
            at = text.index(form)
            raise SystemExit(f"build_demo: a temporary path survived shortening ({tmp.name!r}, in "
                             f"{text[max(0, at - 80):at + len(form) + 40]!r}); not writing it")
    return text


def _scenario(name: str, out: Path) -> None:
    """Build the fixture's repo and session, run `check` against its base commit, keep the page (the only report)."""
    fixture, commands, said = SCENARIOS[name]
    meta = json.loads((FIXTURES / fixture / "repo.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="sv-demo-") as t:
        # the checker compares paths lexically against the repo's real path, so build under the real path
        # (macOS reaches its temp folder through the symlink /var -> /private/var)
        raw, tmp = Path(t), Path(t).resolve()
        repo, config = tmp / "repo", tmp / "config"
        files = {**meta["base"], ".session-verdict.json": json.dumps({"schema": 1, "commands": commands})}
        make_repo(repo, files, when=meta["when"])
        base = sha(repo)
        work = meta["work"]
        if name in WITHOUT_SKIP:  # the stale-claim page shows a stale claim, so its work must not also skip a test
            work = {rel: text.replace('@pytest.mark.skip(reason="flaky in CI")\n', "") for rel, text in work.items()}
        write(repo, work)
        commit_all(repo, "agent work", meta["work_when"])
        sid = meta["session_id"]
        if sid is not None:
            target = config / "projects" / re.sub(r"[/\\:.]", "-", str(repo)) / f"{sid}.jsonl"
            target.parent.mkdir(parents=True)
            text = (FIXTURES / fixture / "session.jsonl").read_text(encoding="utf-8").replace("__REPO__", json.dumps(str(repo))[1:-1])  # JSON-escaped: a Windows path has backslashes
            if said:
                assert said[0] in text
                text = text.replace(*said)
            target.write_text(text, encoding="utf-8", newline="\n")
        if fixture in ASKS:
            (tmp / "state" / "session-verdict" / sid).mkdir(parents=True, mode=0o700)
            (tmp / "state" / "session-verdict" / sid / "asks.json").write_text(
                json.dumps({"asks": ASKS[fixture]}), encoding="utf-8")
        saved = dict(os.environ)
        os.environ.update(HOME=str(tmp / "home"), XDG_STATE_HOME=str(tmp / "state"), CLAUDE_CONFIG_DIR=str(config))
        if os.name == "nt":  # Windows reads the home folder from USERPROFILE; without this the report prints the temp folder as ~\\...
            os.environ["USERPROFILE"] = str(tmp / "home")
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        checked_at, cli._checked_at = cli._checked_at, lambda started: None  # the committed pages hold no time
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                result = check(session_id=sid, repo=repo, base=base, children={}, out_dir=None, config=config,
                               in_session=False, rerun=True)
        finally:
            cli._checked_at = checked_at
            os.environ.clear()
            os.environ.update(saved)
            if os.name == "nt":  # the check holds its state folders open until the process ends; free them for the cleanup
                from session_verdict import winfs

                winfs.release()
        page = result.report_path.read_text(encoding="utf-8")
        (out / f"{name}.html").write_text(_shorten(page, tmp, raw), encoding="utf-8", newline="\n")


GUIDE_FROM = "partial-rerun-fails"  # the demo report that prints the most sections
GUIDE = HERE / "guide.html"
README = HERE / "demo_readme.md"
# one block of the report: its heading and its body
_SECTION = re.compile(r'^<div class="tsec"[^>]*><h2 class="th">([^<]*)</h2>(.*?)</div>$', re.MULTILINE | re.DOTALL)


def _guide(report: str) -> str:
    """The guide page: the report's parts in order, each beside its numbered callout; the rest after it."""
    template = GUIDE.read_text(encoding="utf-8")
    callouts = {item["name"]: demo_text.callout_html(item) for item in demo_text.DATA["callouts"]}
    page = template
    body = report[report.index('<div class="verdict">'):report.index("</main>")]
    parts = [("verdict", re.search(r'<div class="verdict">.*?</div>', body).group(0))]
    gold = re.search(r'<section class="gold">.*?</section>', body, re.DOTALL)
    if gold:
        parts.append(("Do this next", gold.group(0)))
    sections: dict[str, list[str]] = {}
    for m in _SECTION.finditer(body):
        sections.setdefault(_MD_COUNT.sub("", html.unescape(m.group(1))), []).append(m.group(0))
    parts += [(name, "\n".join(found)) for name, found in sections.items()]
    parts.append(("footer", re.search(r'<div class="foot">.*?\n</div>', body, re.DOTALL).group(0)))
    key = re.search(r'<details class="key">.*?</details>', report, re.DOTALL).group(0)
    parts.append((re.search(r"<summary>(.*?)</summary>", key).group(1), key.replace("<details ", "<details open ")))
    shown = {name for name, _ in parts}
    rows, number = [], 0
    for at, (name, piece) in enumerate(parts):
        number += 1
        side = " plain" if name == parts[-1][0] else ""
        edge = " first" if at == 0 else " last" if at == len(parts) - 2 else ""
        rows.append(f'<div class="gl{side}{edge}">{piece}</div><div class="gr">'
                    f'{callouts[name].replace("__N__", str(number))}</div>')
    unseen = []
    for name, callout in callouts.items():
        if name not in shown:
            number += 1
            unseen.append(callout.replace("__N__", str(number)))
    css = "\n".join((SRC / "data" / name).read_text(encoding="utf-8").strip("\n")
                    for name in ("report.css", "safety.css"))
    for token, value in (("__FIXTURE__", GUIDE_FROM), ("__CSS__", css), ("__ROWS__", "\n".join(rows)), ("__UNSEEN__", "\n".join(unseen)),
                         ("__SOURCES__", demo_text.panels_html(demo_text.DATA["sources"])),
                         ("__RUN__", demo_text.panels_html(demo_text.DATA["run"]))):
        page = page.replace(token, value)
    return page


_MD_COUNT = re.compile(r" \(\d+(?: of \d+)?\)$")
# the columns of a section whose rows are laid out as tagged lines (div.trow) in the page
_ROW_COLUMNS = {"What you asked": ("Status", "Ask", "Evidence"),
                "What it said": ("Level", "Claim", "Evidence", "Said by"),
                "Read before you commit": ("Risk", "File", "Why"),
                "Actions claimed": ("Level", "Action", "Evidence"),
                "Your rules": ("Status", "Rule", "Evidence"),
                "Rules of yours that were broken": ("Status", "Rule", "Evidence")}


def _md_inline(raw: str) -> str:
    """One piece of the page's inline HTML as Markdown text: <code> as backticks, <strong> as **, entities decoded,
    then escaped so that a fixture string cannot make a link, an image or raw HTML."""
    text = re.sub(r"</?strong>", "**", re.sub(r"<code>(.*?)</code>", lambda m: f"`{m.group(1)}`", raw, flags=re.DOTALL))
    return demo_text.safe(html.unescape(re.sub(r"<[^>]+>", "", text)))


def _md_table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    return "\n".join(lines + ["| " + " | ".join(c.replace("|", "\\|") for c in row) + " |" for row in rows])


def _md_body(heading: str, body: str) -> str:
    """A section's HTML body as Markdown: its lists, tables, tagged rows and paragraphs, in page order."""
    name = _MD_COUNT.sub("", heading)
    out = []
    for m in re.finditer(r"<(ol|ul)(?: class=\"facts\")?>(.*?)</\1>|<table>(.*?)</table>"
                         r"|((?:<div class=\"trow\">.*?</div>)+)|<p(?: class=\"(?:lv|step)\")?>(.*?)</p>",
                         body.replace('<span class="why">', " <span>").replace("<br>", " "), re.DOTALL):
        if m.group(1):
            items = re.findall(r"<li[^>]*>(.*?)</li>", m.group(2), re.DOTALL)
            lines = []
            for n, item in enumerate(items, 1):
                text, _, block = item.partition("<pre>")
                mark = f"{n}. " if m.group(1) == "ol" else "- "
                lines.append(mark + _md_inline(text) + (
                    "\n\n" + "\n".join("   " + line for line in _md_inline(block.removesuffix("</pre>")).split("\n"))
                    if block else ""))
            out.append("\n".join(lines))
        elif m.group(3):
            head = re.findall(r"<th>(.*?)</th>", m.group(3), re.DOTALL)
            rows = [[_md_inline(c) for c in re.findall(r"<td>(.*?)</td>", row, re.DOTALL)]
                    for row in re.findall(r"<tr>(.*?)</tr>", m.group(3).split("</thead>")[1], re.DOTALL)]
            out.append(_md_table([_md_inline(h) for h in head], rows))
        elif m.group(4):
            rows = []
            for row in re.findall(r'<div class="trow">(.*?)</div>', m.group(4), re.DOTALL):
                cells = [_md_inline(c) for c in re.findall(r"<span[^>]*>(.*?)</span>", row, re.DOTALL)]
                if name == "What it said":  # the page joins the evidence and who said it with a dot
                    evidence, _, said_by = cells[2].rpartition(" \u00b7 ")
                    cells[2:] = [evidence, said_by]
                rows.append(cells)
            out.append(_md_table(list(_ROW_COLUMNS[name]), rows))
        else:
            out.append(_md_inline(m.group(5)))
    return "\n\n".join(out)


def md_parts(page: str) -> list[tuple[str, str | tuple[str, str]]]:
    """The report page in print order as (callout name, Markdown): the verdict lines, the next step, each section as
    (its heading as printed, its Markdown body), then the footer. Blocks under one heading (the claims) are one part."""
    body = page[page.index('<div class="verdict">'):page.index("</main>")]
    tag = re.search(r'<span class="vtag [^"]*">(.*?)</span><span class="vline"[^>]*>(.*?)</span>', body)
    parts = [("verdict", f"**Session verdict: {_md_inline(tag.group(1))}**\n\n**Why:** {_md_inline(tag.group(2))}")]
    gold = re.search(r'<section class="gold"><h2 class="gh">(.*?)</h2>(.*?)</section>', body, re.DOTALL)
    if gold:
        parts.append(("Do this next", (gold.group(1), _md_body(gold.group(1), gold.group(2)))))
    sections: dict[str, list[tuple[str, str]]] = {}
    for section in _SECTION.finditer(body):
        heading = html.unescape(section.group(1))
        sections.setdefault(_MD_COUNT.sub("", heading), []).append((heading, _md_body(heading, section.group(2))))
    for name, found in sections.items():
        heading = found[0][0] if len(found) == 1 else name
        parts.append((name, (heading, "\n\n".join(text for _, text in found))))
    foot = re.search(r'<div class="foot">(.*?)\n</div>', body, re.DOTALL).group(1)
    parts.append(("footer", "\\\n".join(_md_inline(line) for line in re.findall(r"<div>(.*?)</div>", foot))))
    return parts


def _guide_md(report: str, items: str) -> str:
    """docs/demo/README.md: the guide's walkthrough from the fixture's report page, each part followed by its callout."""
    callouts = {item["name"]: item for item in demo_text.DATA["callouts"]}
    rail = "How strong is the evidence"
    parts = md_parts(report)
    shown = {name for name, _ in parts}
    rows, number = [], 0
    for name, body in [*parts, (rail, "")]:
        number += 1
        title = demo_text.inline(callouts[name]["title"], "md")
        if isinstance(body, tuple):  # a section: show the heading the report printed when it differs from the title
            heading = demo_text.safe(body[0])
            body = (f"#### {heading}\n" if demo_text.safe(body[0]) != title else "") + body[1]
        rows.append(f"### {number}. {title}\n\n" + (body + "\n\n" if body else "") + demo_text.callout_md(callouts[name]))
    unseen = []
    for name, item in callouts.items():
        if name not in shown and name != rail:
            number += 1
            unseen.append(f"### {number}. {demo_text.inline(item['title'], 'md')}\n\n{demo_text.callout_md(item)}")
    page = README.read_text(encoding="utf-8")
    for token, value in (("__FIXTURE__", f"`{GUIDE_FROM}`"), ("__ROWS__", "\n\n".join(rows)),
                         ("__UNSEEN__", "\n\n".join(unseen)),
                         ("__SOURCES__", demo_text.panels_md(demo_text.DATA["sources"])),
                         ("__RUN__", demo_text.panels_md(demo_text.DATA["run"])), ("__INDEX__", items)):
        page = page.replace(token, value)
    return page


INDEX = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>session-verdict demo</title>
<style>
__CSS__
.isky h1{font-size:clamp(28px,5vw,42px);line-height:1.2;margin-top:6px}
.list{width:min(94%,780px);margin:0 auto;padding:20px 0 48px;display:flex;flex-direction:column;gap:14px}
.list ul{list-style:none;padding:0;display:flex;flex-direction:column;gap:12px}
.list li{background:var(--card);border:1px solid var(--line);border-radius:19px;padding:14px 20px}
.list li a{font-weight:bold}
.list li p{margin-top:6px}
</style></head><body>
<header class="sky isky">
<div class="word"><span class="brand">Session verdict</span> <span class="kind">demo</span></div>
<h1>session-verdict demo</h1>
</header>
<div class="list">
<h2 class="gh">Demo reports</h2>
<p>Three fixture sessions and three synthetic variants (marked below), each checked by the real tool. Every
page below is the session-verdict-report.html it wrote. Generated by
plugins/session-verdict/tools/build_demo.py; do not edit.</p>
<p><a href="guide.html">Start here: what you will see in a real session</a>, a whole report with each part explained.</p>
<ul>
__ITEMS__</ul>
</div>
</body></html>
"""
# the verdict's chip on the index; the word beside the colour says the same
CHIPS = {"Done": "g-now", "Partly done": "g-stale", "Not done": "g-failed", "Can&#x27;t tell": "g-session"}


def build(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    items, rows = "", []
    for name in SCENARIOS:
        _scenario(name, out)
        page = (out / f"{name}.html").read_text(encoding="utf-8")
        # the verdict and its one-line reason, exactly as the report page wrote them (already escaped)
        tag = re.search(r'<span class="vtag [^"]*">(.*?)</span><span class="vline"[^>]*>(.*?)</span>', page)
        note = f"<p><em>{VARIANTS[name]}</em></p>" if name in VARIANTS else ""
        rows.append(f"| [{demo_text.cell(name)}]({name}.html) | {demo_text.cell(_md_inline(tag.group(1)))} | "
                    f"{demo_text.cell(_md_inline(tag.group(2)))}"
                    f"{' (' + demo_text.cell(VARIANTS[name]) + ')' if name in VARIANTS else ''} |")
        chip = f'<span class="tg {CHIPS[tag.group(1)]}">{tag.group(1)}</span>'
        items += f'<li><a href="{name}.html">{name}</a> {chip}<p>{tag.group(2)}</p>{note}</li>\n'
    guide_page = (out / f"{GUIDE_FROM}.html").read_text(encoding="utf-8")
    (out / "guide.html").write_text(_guide(guide_page), encoding="utf-8", newline="\n")
    table = "| Report | Verdict | Why |\n| --- | --- | --- |\n" + "\n".join(rows)
    (out / "README.md").write_text(_guide_md(guide_page, table), encoding="utf-8", newline="\n")
    css = (SRC / "data" / "report.css").read_text(encoding="utf-8").strip("\n")
    index = INDEX.replace("__CSS__", css).replace("__ITEMS__", items)
    (out / "index.html").write_text(index, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent.parent.parent / "docs" / "demo")
