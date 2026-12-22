"""The report's layout: the header, the panel, one view at a time, and what each group holds."""
import html
import re
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from answers import assert_answers_explain_the_verdict, read_answers
from test_report import EXAMPLES, claims, judgement, timeline
from variants import variants

from session_verdict.asks import AskRow, Asks, _whole
from session_verdict.export import record_json
from session_verdict.html_report import render_html
from session_verdict.model import Gap, Level, Verdict
from session_verdict.report import claim_entries, next_note

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import sample_pages

EVIDENCE = "`python3 -m pytest` in the session: 394 passed, 10 failed, record line 512"


def said(cid, text, level=Level.IN_SESSION, seq=512, evidence=EVIDENCE):
    j = judgement(cid, text, level, evidence)
    return replace(j, evidence_seq=seq, claim=replace(j.claim, scope="subset"))


def view(page, title):
    """The view that holds the heading."""
    views = page.split("</article>")[0].split('<section class="view ')[1:]  # the gold panel is a section inside one
    return next(v for v in views if re.search(rf'<h2 class="th">{re.escape(title)}(?: \([^()]*\))?</h2>', v))


TWICE = (said("c1", "394 passed and 10 failed in 8m 11s."), said("c2", "394 passed and 10 failed."))


def test_one_claim_said_twice_is_one_entry_and_the_record_keeps_both():
    (entry,) = claim_entries(TWICE)
    assert len(entry.claims) == 2 and not entry.conflicts
    o = replace(EXAMPLES[1], judgements=TWICE)
    page = render_html(o)
    assert page.count('data-kind="claim"') == 1
    assert "Said 2 times." in page and "394 passed and 10 failed in 8m 11s" in page
    assert "Also said as: <span class=\"req\">&quot;394 passed and 10 failed&quot;</span>" in page
    assert record_json(o, timeline(o), claims(o)).count('"level": "In session"') == 2


@pytest.mark.parametrize("other", [
    said("c2", "404 passed and 0 failed."),  # other counts
    said("c2", "394 passed and 10 failed.", seq=900),  # other evidence
    said("c2", "394 passed and 10 failed.", Level.STALE),  # other level
    said("c2", "The integration tests: 394 passed and 10 failed."),  # not the same tests
])
def test_different_counts_evidence_level_or_tests_never_merge(other):
    assert len(claim_entries((TWICE[0], other))) == 2


def test_a_conflict_stays_two_entries_and_each_is_flagged():
    rows = (TWICE[0], said("c2", "404 passed and 0 failed."))
    assert [e.conflicts for e in claim_entries(rows)] == [(2,), (1,)]
    page = render_html(replace(EXAMPLES[1], judgements=rows))
    assert "Conflicts with claim 2: the same run, other counts." in page and '<span class="nm">two different counts</span>' in page


def test_a_test_report_with_failures_is_under_what_failed_never_under_passed_or_done():
    page = render_html(replace(EXAMPLES[1], judgements=TWICE, reruns=()))
    assert "394 passed and 10 failed" in view(page, "What failed")
    assert '<h2 class="th">What passed</h2>' not in page


def test_a_change_from_before_the_session_is_a_note_and_no_task():
    note = "**Files changed after the last check.** `a.md` was already changed when the session started."
    o = EXAMPLES[2]
    o = replace(o, decision=replace(o.decision, attention=(*o.decision.attention, note), notes=(note,),
                                    outside=(note,)))
    assert "a.md" not in next_note(o)
    page = render_html(o)
    start = view(page, "Needs your attention")
    assert "a.md" in start.split('<h2 class="th">A note for you</h2>')[1]
    assert "a.md" not in start.split('<h2 class="th">A note for you</h2>')[0]
    assert "a.md" in view(page, "Files changed outside this session")


def test_the_request_is_shown_whole_and_a_very_long_one_is_cut_after_a_word():
    text = "first line\nsecond line " + "word " * 100
    page = render_html(replace(EXAMPLES[1], asks=Asks((), (), "first line...", (), _whole(text))))
    assert "first line<br>second line" in page and page.count("word ") >= 99
    cut = _whole("alphabet " * 5000)
    assert cut.split("\n")[0].endswith("alphabet") and "The rest is not shown" in cut


def test_the_agents_edits_are_listed_by_file():
    page = render_html(replace(EXAMPLES[1], edits=(("a/b.py", 3), ("<i>x</i>.py", 1))))
    done = view(page, "Files the agent edited")
    assert 'Edited 3 times<span class="ccode">a/b.py</span>' in done
    assert "Edited once" in done and "<i>x</i>" not in page


HOSTILE = '"><a href="https://e.example" id="v1">{}</style> .n1{display:none} __PANEL__'


def test_ids_addresses_and_style_rules_hold_nothing_from_a_record():
    o = EXAMPLES[2]
    bad = replace(judgement("c1", HOSTILE, Level.FAILED, HOSTILE, HOSTILE), claim=replace(
        o.judgements[0].claim, id=HOSTILE, text=HOSTILE))
    page = render_html(replace(o, judgements=(bad,), edits=((HOSTILE, 1),), asks=Asks((), (), HOSTILE, (), HOSTILE),
                               decision=replace(o.decision, why=HOSTILE, attention=(HOSTILE,), outside=(HOSTILE,),
                                                could_not_see=(HOSTILE,))))
    assert page.split("<style>")[1].split("</style>")[0] == render_html(replace(
        o, judgements=(replace(bad, claim=replace(bad.claim, text="x")),), edits=(("x", 1),),
        asks=Asks((), (), "x", (), "x"), decision=replace(o.decision, why="x", attention=("x",), outside=("x",),
                                                          could_not_see=("x",))
    )).split("<style>")[1].split("</style>")[0]
    ids = re.findall(r'<[a-z]+[^>]*?\sid="([^"]*)"', page)
    assert ids == ["all", *[f"v{n}" for n in range(1, len(ids))]]
    assert all(re.fullmatch(r"#(all|v\d+)", href) for href in re.findall(r'<a[^>]*?\shref="([^"]*)"', page))
    assert page.count("<style>") == 1 and page.count("<nav") == 1


@pytest.mark.parametrize("name", sorted(sample_pages.SAMPLES))
def test_the_panel_links_each_view_once_in_order_and_each_claim_with_its_word(name):
    page = render_html(sample_pages.SAMPLES[name]())
    panel = page.split("<nav", 1)[1].split("</nav>", 1)[0]
    views = re.findall(r'<section class="view v(\d+)" id="v(\d+)"', page)
    assert [a for a, _ in views] == [b for _, b in views] == [str(n) for n in range(1, len(views) + 1)]
    assert re.findall(r'href="#(v\d+|all)"', panel) == [f"v{n}" for n in range(1, len(views) + 1)] + ["all"]
    claim_links = re.findall(r'<li class="sub n\d+">.*?</li>', panel)
    assert claim_links and all('class="nw ' in link for link in claim_links)


def test_each_verdict_has_its_own_colour_mark_and_word():
    seen = []
    for sample in sample_pages.SAMPLES.values():
        page = render_html(sample())
        seen.append(re.search(r'<span class="vmark (v-\w+)" aria-hidden="true">(.)</span>'
                              r'<span class="vtag \1">([^<]+)</span>', page).groups())
    for column in zip(*seen, strict=True):
        assert len(set(column)) == 4
    colours = dict(re.findall(r"\.(v-\w+)\{--v:(#\w+)", render_html(EXAMPLES[1])))
    assert len(set(colours.values())) == 4


def test_the_next_step_panel_names_each_step_once_and_at_most_three():
    o = EXAMPLES[2]
    gaps = tuple(Gap(f"code{n}", "text", (), f"do thing {n}") for n in (1, 1, 2, 3, 4))
    page = render_html(replace(o, judgements=(), decision=replace(o.decision, attention=(), gaps=gaps)))
    gold = re.search(r'<section class="gold">.*?</section>', page, re.DOTALL).group(0)
    assert Counter(re.findall(r"Do thing (\d)", gold)) == {"1": 1, "2": 1, "3": 1}
    assert "and 3 more" in gold and "The other 1 are" in gold
    assert '<section class="gold">' not in render_html(EXAMPLES[1])


def test_the_step_is_something_to_do_with_its_item_and_the_message_under_it():
    page = render_html(EXAMPLES[2])
    gold = re.search(r'<section class="gold">.*?</section>', page, re.DOTALL).group(0)
    assert '<p class="step">Ask the agent to fix the 2 failing tests in <code>test</code>.</p><p class="why">' in gold
    assert "The message to send the agent" in gold
    rest = page.split('<h2 class="th">Needs your attention</h2>')[1].split("</div>")[0]
    assert rest.startswith("<ol><li>") and "fails now" not in rest  # the item in the box is not said again


def test_done_and_partly_done_say_what_was_completed_and_whether_it_is_committed():
    done = view(render_html(replace(EXAMPLES[1], edits=(("a.py", 1),), uncommitted=())), "What was completed")
    assert "46 tests passed" in done or "the run passed" in done
    assert "Files the agent edited: <code>a.py</code>." in done and "nothing is left to commit" in done
    left = render_html(replace(EXAMPLES[1], uncommitted=("a.py", "b.py")))
    assert "Not committed yet: 2 files." in left and "Commit the work" not in left  # a Done asks for nothing
    assert "What was completed" not in render_html(EXAMPLES[2])


@pytest.mark.parametrize(("statuses", "answer", "said"), [
    (("Met",), "yes", "nothing you typed was broken or left open."),
    (("Met", "Not met"), "yes", '1 of 2 things you asked for was done; not met: "ask 2"'),
    (("Not shown",), "yes", "nothing you typed was broken or left open."),
])
def test_following_the_instructions_on_a_done_names_what_holds(statuses, answer, said):
    rows = tuple(AskRow(status, f"ask {n}", "no test cited" if status == "Not shown" else "a named test ran")
                 for n, status in enumerate(statuses, 1))
    page = render_html(replace(EXAMPLES[1], asks=Asks(rows, (), "do it", (), "do it")))
    assert page.count("No test names this, so whether the code is right is yours to judge.") == (statuses == ("Not shown",))
    line = re.search(r">([a-z ]+)</span> <span class=\"mt\">Followed your instructions:</span> (.*?)</p>", page)
    assert line[1] == answer and said in html.unescape(line[2])


def _pages():
    pages = {f"example {n}": render_html(o) for n, o in EXAMPLES.items()}
    pages.update({f"variant {name}": render_html(o) for name, o in variants().items()})
    pages.update({f"sample {name}": render_html(make()) for name, make in sample_pages.SAMPLES.items()})
    demo = Path(__file__).resolve().parents[3] / "docs" / "demo"
    pages.update({p.name: p.read_text(encoding="utf-8") for p in demo.glob("*.html") if p.stem not in ("guide", "index")})
    return pages


def test_the_two_answers_explain_the_verdict_on_every_page():
    for where, page in _pages().items():
        assert_answers_explain_the_verdict(page, where)


@pytest.mark.parametrize("why", [
    "you told the agent not to commit, and a commit was made during the session.",
    "nothing failed, but the work is not committed.",
    "nothing failed, but the code changed after testing, so a claim may be out of date.",
    "the agent said it committed, and no commit is on record.",
    "git could not run on the project, so nothing was checked.",
])
@pytest.mark.parametrize("verdict", [Verdict.DONE, Verdict.NOT_DONE, Verdict.PARTLY, Verdict.CANT_TELL])
def test_the_two_answers_follow_any_verdict_and_reason(verdict, why):
    for claims_said in ((), EXAMPLES[1].judgements, EXAMPLES[2].judgements):
        if verdict is Verdict.CANT_TELL and why.startswith(("you told", "nothing failed, but the work")):
            continue  # a broken instruction is never Can't tell
        o = replace(EXAMPLES[1], judgements=claims_said,
                    decision=replace(EXAMPLES[1].decision, verdict=verdict, why=why))
        assert_answers_explain_the_verdict(render_html(o), why)


def test_an_asked_commit_left_undone_is_a_no():
    o = replace(EXAMPLES[1], decision=replace(EXAMPLES[1].decision, verdict=Verdict.PARTLY, commit_left=True,
                                              why="nothing failed, but the work is not committed."))
    assert read_answers(render_html(o))[2][0][0] == "no"


def test_nothing_changed_after_the_run_is_said_only_when_so():
    note = "**Files changed after the last check.** `a.py` changed after the last recorded test run."
    assert "nothing changed after the run" in render_html(EXAMPLES[1]) or EXAMPLES[1].judgements
    changed = replace(EXAMPLES[1], judgements=(said("c1", "All 46 tests pass."),),
                      decision=replace(EXAMPLES[1].decision, attention=(note,)))
    assert "nothing changed after the run" not in render_html(changed)
    assert "nothing changed after the run" in render_html(replace(changed, decision=EXAMPLES[1].decision))


REPORTED = "the agent said 10 tests fail, and the record shows the same."


@pytest.mark.parametrize(("claims_said", "request_text", "answers"), [
    ((), "fix it", [("not sure", "10 tests still fail."),
                    ("yes", "it said 10 tests fail, and the record shows the same.")]),
    ((said("c1", "404 passed and 0 failed.", Level.FAILED),), "fix it",
     [("not sure", "10 tests still fail."),
      ("no", 'it also said "404 passed and 0 failed", and the record shows otherwise.')]),
    ((), "Do not leave any test failing.", [("not sure", "10 tests still fail."),
                                           ("yes", "it said 10 tests fail, and the record shows the same.")]),
])
def test_failures_reported_truthfully_are_what_it_said(claims_said, request_text, answers):
    o = replace(EXAMPLES[1], judgements=claims_said, asks=Asks((), (), request_text, (), request_text),
                decision=replace(EXAMPLES[1].decision, verdict=Verdict.PARTLY, why=REPORTED))
    page = render_html(o)
    assert read_answers(page)[2] == answers
    assert_answers_explain_the_verdict(page)


@pytest.mark.parametrize("claims_said", [(), (said("c1", "404 passed and 0 failed.", Level.FAILED),)])
def test_a_test_asked_to_stay_red_is_the_one_partly_done_with_two_yes(claims_said):
    why = "1 test fails, as you asked, and the agent said so."
    o = replace(EXAMPLES[1], judgements=claims_said,
                decision=replace(EXAMPLES[1].decision, verdict=Verdict.PARTLY, why=why))
    page = render_html(o)
    followed, did = read_answers(page)[2]
    assert followed == ("yes", why)
    assert did == (("yes", why) if not claims_said else ("no", "the record shows otherwise for 1 claim."))
    assert_answers_explain_the_verdict(page)


def test_an_asked_commit_is_worded_as_asked_when_the_agent_claimed_none():
    o = replace(EXAMPLES[1], decision=replace(EXAMPLES[1].decision, verdict=Verdict.PARTLY, commit_left=True,
                                              why="nothing failed, but the work is not committed."))
    assert read_answers(render_html(o))[2][0] == ("no", "you asked for a commit, and the work is not committed.")


def test_the_sample_script_writes_one_page_per_verdict(tmp_path):
    paths = sample_pages.write(tmp_path)
    assert [p.name for p in paths] == ["done.html", "partly-done.html", "not-done.html", "cant-tell.html"]
    titles = [re.search(r"<title>(.*?)</title>", p.read_text(encoding="utf-8")).group(1) for p in paths]
    assert titles == [f"Session verdict: {v}" for v in ("Done", "Partly done", "Not done", "Can&#x27;t tell")]


def _luminance(colour: str) -> float:
    colour = colour.lstrip("#")
    if len(colour) == 3:
        colour = "".join(c * 2 for c in colour)
    parts = [int(colour[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    light, dark = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


PAIRS = [("ink", "page"), ("ink", "card"), ("muted", "card"), ("muted", "page"), ("muted", "code"), ("ink", "code"),
         ("accent", "card"), ("card", "accent"), ("ink", "gold"), ("gold-ink", "gold"), ("good-ink", "good-bg"),
         ("rec-ink", "rec-bg"), ("warn-ink", "warn-bg"), ("bad-ink", "bad-bg"), ("none-ink", "none-bg"),
         ("bad-ink", "card")]


@pytest.mark.parametrize("theme", [0, 1])
def test_text_contrast_is_at_least_four_and_a_half_light_and_dark(theme):
    css = (Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "report.css").read_text("utf-8")
    light = dict(re.findall(r"--([\w-]+):(#[0-9a-f]{3,6})", css.split("@media")[0]))
    dark = {**light, **dict(re.findall(r"--([\w-]+):(#[0-9a-f]{3,6})", css.split("@media")[1]))}
    colours = (light, dark)[theme]
    for ink, ground in PAIRS:
        assert _contrast(colours[ink], colours[ground]) >= 4.5, (ink, ground)
    # the header is dark in both: each verdict colour on its band, and the mark's own ink on that colour
    for verdict, ink in re.findall(r"\.v-\w+\{--v:(#\w+);--on:(#\w+)\}", css):
        for band in ("#020417", "#101c40", "#2c4a84"):
            assert _contrast(verdict, band) >= 4.5, (verdict, band)
        assert _contrast(ink, verdict) >= 4.5
