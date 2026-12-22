"""The plain-writing rules (data/plain_limits.json, data/plain_words.json) over the sentences the report writes itself.

Out of scope: quoted text (the agent's claims and the person's request), commands, paths, and anything in backticks.
"""
import ast
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from demo_recorded import partial_page
from test_report import EXAMPLES
from variants import variants

from session_verdict.html_report import render_html

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src" / "session_verdict"
DEMO = HERE.parent.parent.parent / "docs" / "demo"
LIMITS = json.loads((SRC / "data" / "plain_limits.json").read_text(encoding="utf-8"))
WORDS = json.loads((SRC / "data" / "plain_words.json").read_text(encoding="utf-8"))
BANNED = {**WORDS["code"], **WORDS["plain"]}
_BANNED = re.compile(r"(?<![\w.\-/`])(" + "|".join(re.escape(w) for w in sorted(BANNED, key=len, reverse=True))
                     + r")(?![\w\-/`]|\.\w)", re.IGNORECASE)

_QUOTED = re.compile(r'"[^"]*"|“[^”]*”')
_CODE = re.compile(r"`[^`]*`|<command>")
_PATH = re.compile(r"(?<!\w)(?:[~…./]*[\w.\-]*/[\w.\-/]+|[\w\-]+\.(?:py|json|md|js|ts|toml|html|jsonl)|--?[a-z][\w\-]*"
                   r"(?:[= ]<[\w ]+>)?|[0-9a-f]{7,}…?)(?!\w)")


def clean(text: str) -> str:
    """The tool's own words: code spans, quotes, paths, flags and ids are each taken out."""
    return _PATH.sub(" ", _QUOTED.sub(" q ", _CODE.sub(" c ", text)))


def sentences(text: str) -> list[str]:
    return [s for s in (part.strip() for part in re.split(r"(?<=[.!?])\s+|\n", text)) if s]


def count(sentence: str) -> int:
    return len([w for w in sentence.split() if re.search(r"[A-Za-z0-9]", w)])


def problems(text: str, limit: int, where: str) -> list[str]:
    out = []
    for sentence in sentences(clean(text)):
        if count(sentence) > limit:
            out.append(f"{where}: {count(sentence)} words (limit {limit}): {sentence}")
        out += [f"{where}: {m.group(1)!r} (say {BANNED[m.group(1).lower()]!r}): {sentence}"
                for m in _BANNED.finditer(sentence)]
    return out


class _Page(HTMLParser):
    """(kind, section, text) for each piece the tool wrote; quoted text and code never reach the text."""

    VOID = frozenset({"meta", "br", "hr", "img", "input", "link"})

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.pieces, self.section, self.buffer = [], [], "", []

    def _flush(self):
        text = "".join(self.buffer).strip()
        self.buffer = []
        if not text:
            return
        classes = [c for _, c in self.stack]
        tags = [t for t, _ in self.stack]
        if {"style", "title", "pre"} & set(tags) or "what" in classes:
            return  # the page's own style; a claim, an ask, a path or a command
        kind = "heading" if "h2" in tags else "why" if "vline" in classes else "text"
        if kind == "heading":
            self.section = text
        elif "ev" in classes and self.section == "Read before you commit":
            kind = "cell-why"
        self.pieces.append((kind, self.section, text))

    def handle_starttag(self, tag, attrs):
        if tag in ("code", "strong"):
            if tag == "code":
                self.stack.append((tag, ""))
                self.buffer.append(" `c` ")
            return
        self._flush()
        if tag not in self.VOID:
            self.stack.append((tag, dict(attrs).get("class") or ""))

    def handle_endtag(self, tag):
        if tag == "strong":
            return
        if tag != "code":
            self._flush()
        while self.stack and self.stack.pop()[0] != tag:
            pass

    def handle_data(self, data):
        if not (self.stack and self.stack[-1][0] == "code"):
            self.buffer.append(data)


def page_problems(page: str, where: str) -> list[str]:
    parser = _Page()
    parser.feed(page)
    limit = {"heading": LIMITS["heading_words"], "why": LIMITS["why_line_words"],
             "cell-why": LIMITS["table_why_cell_words"], "text": LIMITS["sentence_words"]}
    return [p for kind, _, text in parser.pieces for p in problems(text, limit[kind], f"{where} {kind}")]


def pages() -> dict[str, str]:
    """Every golden and snapshot page: the examples, the variants, the demo reports and the no-session snapshot."""
    out = {f"example{n}": render_html(o) for n, o in EXAMPLES.items()}
    out.update({f"variant {name}": render_html(o) for name, o in variants().items()})
    out.update({p.name: p.read_text(encoding="utf-8") for p in sorted(DEMO.glob("*.html")) if p.stem not in
                ("guide", "index")})
    out["no_session"] = (HERE / "snapshots" / "no_session.html").read_text(encoding="utf-8")
    return out


@pytest.mark.parametrize("name", sorted(pages()))
def test_page_sentences_are_plain(name):
    assert page_problems(pages()[name], name) == []


# modules whose every sentence can reach the report: the fixtures reach only some of them
REPORT_MODULES = ["actions", "antigravity", "attribution", "basefile", "claude_code", "cursor_transcript",
    "findings", "judge_after", "judge_between", "judge_change", "judge_clear", "judge_core", "judge_exec",
    "judge_names", "judge_target", "judge_text", "lineage", "prohibitions", "recover", "report", "rerun_deps",
    "rerun_env", "setting", "verdict", "weaken", "vendors/gemini_session", "vendors/goose_session",
    "vendors/kimi_session", "vendors/opencode_export", "vendors/openhands_events", "vendors/recorded"]
WORD_FILES = {"asks.json": "words", "detect.json": "words", "risk.json": "words"}
_NOT_PROSE = re.compile(r"\\[bsdw.(\[]|\(\?|^\s*<|class=|^SELECT |^#!|^import |\^|\[\\")


# record.json reason codes the verdict logic compares; they are never written on the page
NOT_SHOWN = {"ran outside the repo", "runner not known equal"}


def source_sentences(path: Path):
    """Each string the module writes that reads as a sentence (four words or more), its values shown as one word."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and ast.get_docstring(node):
            skip.add(id(node.body[0].value))
        if isinstance(node, ast.JoinedStr):
            skip.update(id(v) for v in ast.walk(node) if v is not node)
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.JoinedStr):
            text = "".join(v.value if isinstance(v, ast.Constant) else "x" for v in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = re.sub(r"\{\w*\}", "x", node.value)
        else:
            continue
        if len(re.findall(r"[A-Za-z']{2,}", text)) >= 4 and not _NOT_PROSE.search(text) and text not in NOT_SHOWN:
            yield node.lineno, text


@pytest.mark.parametrize("module", REPORT_MODULES)
def test_source_sentences_are_plain(module):
    found = [p for line, text in source_sentences(SRC / f"{module}.py")
             for p in problems(text, LIMITS["sentence_words"], f"{module}.py:{line}")]
    assert found == []


@pytest.mark.parametrize("name", sorted(WORD_FILES))
def test_data_sentences_are_plain(name):
    words = json.loads((SRC / "data" / name).read_text(encoding="utf-8"))[WORD_FILES[name]]
    limit = LIMITS["table_why_cell_words"] if name == "risk.json" else LIMITS["sentence_words"]
    found = [p for key, text in words.items()
             for p in problems(re.sub(r"\{\w+\}", "x", text), limit, f"{name} {key}")]
    assert found == []


def test_the_checker_finds_what_it_should():
    long = " ".join(["word"] * 21) + "."
    assert problems(long, 20, "t") and problems("The repo moved.", 20, "t")
    assert not problems('The claim "the repo is fine" and `repo` in `x.py` pass.', 20, "t")
    assert page_problems('<div class="tsec"><h2 class="th">one two three four five six seven eight nine</h2></div>', "t")


BASELINE = HERE / "plain_before.json"  # read from main's pages before the wording changed
_VERDICT = re.compile(r'<span class="vtag [^"]*">(.*?)</span>')
_CLAIM = re.compile(r'<div class="trow"><span class="tg [^"]*">(.*?)</span><span class="what">(.*?)</span>'
                    r'<span class="ev">(.*?)</span></div>')
_CODE_OR_NUMBER = re.compile(r"<code>.*?</code>|(?<![\w.])\d+(?![\w.])")
_CLAIM_BLOCK = re.compile(r'^<div class="tsec" data-kind="claim">.*</div>$', re.MULTILINE)


def facts_of(page: str) -> dict:
    """What the wording must not move: the verdict, each row's level and quoted text, the claims and their evidence's
    commands and line numbers."""
    body = page[page.index('<div class="verdict">'):page.index('<div class="foot">')]
    claims = [row for block in _CLAIM_BLOCK.findall(body) for row in _CLAIM.findall(block)]
    return {"verdict": _VERDICT.search(body).group(1),
            "rows": [list(row[:2]) for row in _CLAIM.findall(body) if not row[1].startswith("Subagent")],
            "said": [row[1] for row in claims],
            "evidence": sorted(found for row in claims for found in _CODE_OR_NUMBER.findall(row[2]))}


def test_the_verdicts_and_counts_are_those_from_before_the_wording_changed():
    before = json.loads(BASELINE.read_text(encoding="utf-8"))
    now = {**pages(), "partial.html": partial_page()}  # the run the baseline was read from
    assert sorted(before) == sorted(now)
    for name, page in now.items():
        assert facts_of(page)["verdict"] == before[name]["verdict"], name
        assert facts_of(page)["said"] == before[name]["said"], name
        assert [r[0] for r in facts_of(page)["rows"]] == [r[0] for r in before[name]["rows"]], name
        assert facts_of(page)["evidence"] == before[name]["evidence"], name
