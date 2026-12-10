"""report.html: the four verdict examples byte for byte, the same content as report.md, and inert untrusted text."""
import copy
import re
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path

import pytest
from test_report import EXAMPLES, SECRET, judgement, rr

from session_verdict.html_report import render_html
from session_verdict.model import Level, Mismatch, Verdict
from session_verdict.report import render
from session_verdict.risk import ReadFirst, Row

SNAP = Path(__file__).parent / "snapshots"
HOSTILE = "<script>alert(1)</script> \"quoted\" 'single' & \u202eevil\u202c \u2066x\u2069 __SECTIONS__ __CSS__ \\<b>"


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_golden_examples_byte_for_byte(n):
    assert render_html(EXAMPLES[n]) == (SNAP / f"example{n}.html").read_text(encoding="utf-8")


def test_same_input_same_bytes():
    for o in EXAMPLES.values():
        assert render_html(o) == render_html(copy.deepcopy(o))


class _Collect(HTMLParser):
    """The tags, attributes and visible text of a page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.attrs, self.text, self.skip = [], [], [], 0

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, k, v) for k, v in attrs]
        self.skip += tag in ("style", "title")

    def handle_endtag(self, tag):
        self.skip -= tag in ("style", "title")

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)


def parse(page):
    c = _Collect()
    c.feed(page)
    return c


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_self_contained_no_script_no_network(n):
    page = render_html(EXAMPLES[n])
    c = parse(page)
    assert not {"script", "link", "img", "iframe", "object", "embed", "form", "base"} & set(c.tags)
    assert not [a for a in c.attrs if a[1].startswith("on") or a[1] in ("href", "src", "srcset", "action")]
    assert not re.search(r"https?://|url\(|@import", page)
    assert "Content-Security-Policy" in page and "__" not in page
    assert "font-family" in page and page.index('"Outfit"') < page.index("system-ui")
    assert page.index('"IBM Plex Mono"') < page.index("ui-monospace")
    assert "prefers-color-scheme: dark" in page


def _words(text):
    return re.sub(r"[^\w']+", " ", text).split()


def _md_words(md):
    """The words report.md shows, without its Markdown syntax, table header rows and section titles."""
    md = md.replace("\\", "")
    md = re.sub(r"^\| (Level|Command|Subagent|Risk) .*\n\| --- .*\n", "", md, flags=re.MULTILINE).replace("|", " ")
    md = re.sub(r"^# Session verdict: ", "", md, flags=re.MULTILINE).replace("**Why:** ", "")
    md = re.sub(r"^(\d+\.|-) |^#+ .*$|^---$", "", md, flags=re.MULTILINE)
    return _words(md.replace("`", "").replace("**", ""))


def _html_words(page):
    """The words of the report panel, without its section titles, table header rows."""
    panel = page[page.index('<section class="term"'):page.index("</section>")]
    panel = re.sub(r"<thead>.*?</thead>|<h2 .*?</h2>", "", panel)
    panel = re.sub(r'<div class="tbar">.*?</div>', "", panel)
    return _words(" ".join(parse(panel).text))


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_same_content_as_the_markdown_report(n):
    assert _html_words(render_html(EXAMPLES[n])) == _md_words(render(EXAMPLES[n]))


def test_same_content_with_other_subagent_rows():
    mismatches = (Mismatch("b7e2c3d4", "Tests pass.", "never ran", 12, True),
                  Mismatch("child:session_01KXABCD", "Works.", "`npm test` exit 1", 30, False))
    for o in (replace(EXAMPLES[3], mismatches=mismatches, subagent_count=2), replace(EXAMPLES[3], subagent_count=1),
              replace(EXAMPLES[1], reruns=(rr("test", "failed", "exit 1", exit_code=1, failed=3),
                                           rr("t", "could_not_run", "no copy", exit_code=None, checked="")))):
        assert _html_words(render_html(o)) == _md_words(render(o))


def test_sections_in_the_same_order_and_omitted_the_same_way():
    for o in (EXAMPLES[1], EXAMPLES[4], replace(EXAMPLES[4], judgements=(), decision=replace(
            EXAMPLES[4].decision, could_not_see=(), attention=()))):
        titles = [re.sub(r" \(\d+\)", "", t) for t in re.findall(r'<h2 class="th">(.*?)</h2>', render_html(o))]
        md = [re.sub(r" \(\d+\)", "", t) for t in re.findall(r"^## (.*)$", render(o), flags=re.MULTILINE)]
        md = ["What the agent said" if t == "Final claims" else t for t in md]
        assert titles == md


def test_no_shortcuts_section_and_no_unbuilt_sections():
    for o in EXAMPLES.values():
        page = render_html(o).upper()
        titles = [t.upper() for t in re.findall(r'<h2 class="th">(.*?)</h2>', render_html(o))]
        for word in ("SHORTCUT", "WHAT YOU ASKED", "NONE FOUND"):
            assert word not in page
        # NEXT is built (SV-P4d2): at most one, and none for Can't tell
        nexts = [t for t in titles if t.startswith("NEXT")]
        assert len(nexts) <= 1 and (not nexts or o.decision.verdict is not Verdict.CANT_TELL)


def test_verdict_tag_and_one_line():
    page = render_html(EXAMPLES[2])
    assert '<span class="vtag v-not">Not done</span>' in page
    assert 'class="vline">the configured <code>test</code> command fails in a clean copy.</span>' in page
    assert 'class="tg g-failed">Failed</span>' in page and 'class="tg g-none">Not backed</span>' in page


# untrusted text


def hostile(o):
    j = judgement("c9", HOSTILE, Level.IN_SESSION, f"`{HOSTILE}` exit 0 {SECRET}", HOSTILE)
    return replace(o, judgements=(j,), reruns=(rr(HOSTILE, "could_not_run", HOSTILE, exit_code=None,
                                                   checked=HOSTILE),),
                   mismatches=(Mismatch(HOSTILE, HOSTILE, HOSTILE, 3, False),),
                   decision=replace(o.decision, why=HOSTILE, attention=(HOSTILE,),
                                    could_not_see=(HOSTILE, f"x\n\n    {HOSTILE}")),
                   facts=replace(o.facts, branch=HOSTILE, base_ref=HOSTILE, record_path_display=HOSTILE),
                   read_first=ReadFirst((Row("HIGH", f"{HOSTILE}`/x|y", HOSTILE), Row("LOW", HOSTILE, SECRET)), HOSTILE))


def test_hostile_text_is_escaped_scrubbed_and_redacted():
    page = render_html(hostile(EXAMPLES[1]))
    c = parse(page)
    assert "<script" not in page.lower() and "script" not in c.tags
    assert "&lt;script&gt;" in page and "&quot;quoted&quot;" in page and "&#x27;single&#x27;" in page
    assert "&amp;" in page
    assert not re.search("[\u202a-\u202e\u2066-\u2069]", page)
    assert "ghp_" not in page
    assert not [a for a in c.attrs if a[1].startswith("on")]
    assert "__SECTIONS__" not in page and "__CSS__" not in page and "_&#95;SECTIONS_&#95;" in page
    assert c.tags.count("style") == 1 and page.count("<title>") == 1


def test_control_characters_are_shown_not_written():
    page = render_html(replace(EXAMPLES[1], decision=replace(EXAMPLES[1].decision, why="a\x1b[31mb\x00c\x9bd")))
    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", page)
    assert "\\x1b" in page and "\\x00" in page


def test_a_stray_double_star_is_text_not_bold():
    page = render_html(replace(EXAMPLES[1], decision=replace(EXAMPLES[1].decision, why="2 ** 3 and `a**b`")))
    assert "2 ** 3 and <code>a**b</code>" in page and "<strong>" not in page


def test_markdown_escapes_are_shown_as_the_character():
    page = render_html(replace(EXAMPLES[1], decision=replace(EXAMPLES[1].decision, why="a \\<b> \\[c\\] \\\\d")))
    assert "a &lt;b&gt; [c] \\d" in page


def test_read_first_tags_use_the_demo_classes_and_are_capped():
    rows = tuple(Row("HIGH", f"a{i}.py", "r") for i in range(11)) + (Row("LOW", "z.md", "Documentation"),)
    page = render_html(replace(EXAMPLES[1], read_first=ReadFirst(rows)))
    assert page.count('class="tg g-high">HIGH</span>') == 10 and "g-low" in page.split("</style>")[0]
    assert "And 2 more, not shown: 1 HIGH, 0 MEDIUM, 1 LOW." in page
    assert "z.md" not in page.split("</style>")[1]


def test_read_first_is_omitted_when_there_is_nothing_to_rank():
    for rf in (ReadFirst(), ReadFirst((), unlisted="git failed: x"), None):
        o = replace(EXAMPLES[1], read_first=rf)
        assert "Read before you commit" not in render_html(o) and "Read before you commit" not in render(o)


def test_ranked_files_have_the_same_words_in_both_reports():
    rows = (Row("HIGH", "we<b>ird`.py", "Schema <migration>"), Row("LOW", "only.py", "Documentation"))
    for o in (replace(EXAMPLES[4], read_first=ReadFirst(rows)), replace(EXAMPLES[4], read_first=ReadFirst(rows[1:], "n"))):
        page = render_html(o)
        assert _html_words(page) == _md_words(render(o))
        assert "<b>" not in page and "Read before you commit" in re.findall(r'<h2 class="th">(.*?)</h2>', page)


def test_the_file_a_transcript_was_read_from_is_in_the_footer_of_both_reports():
    from dataclasses import replace as rep
    o = rep(EXAMPLES[1], facts=rep(EXAMPLES[1].facts, read_from="/x/dir<b>/abc`d`.jsonl"))
    md, page = render(o), render_html(o)
    assert "Transcript read from the file" in md and "Transcript read from the file" in page
    assert "<b>" not in page and "`d`" not in md
    assert _html_words(page) == _md_words(md)
