"""The report: the example outcomes the tests share, and the rules the page keeps (session-verdict-report.html is the only report)."""
import copy
import re
from dataclasses import replace
from pathlib import Path

import pytest
from htmltext import html_text

from session_verdict.claims import Claims
from session_verdict.export import record_json
from session_verdict.html_report import render_html
from session_verdict.model import (
    Actor,
    AgentInfo,
    Capture,
    Claim,
    Event,
    Judgement,
    Kind,
    Level,
    Mismatch,
    RerunResult,
    Source,
    Status,
    Timeline,
    Verdict,
)
from session_verdict.report import MADE_BY, Outcome, RunFacts
from session_verdict.risk import ReadFirst, Row
from session_verdict.verdict import DONE_WHY, Decision

SNAP = Path(__file__).parent / "snapshots"
SECRET = "ghp_" + "a" * 40
CHECKED = "your files (commit 1c2d3e4 + 2 uncommitted files)"


def claim(cid: str, text: str, topic: str = "test", agent: str = "main") -> Claim:
    """A final claim."""
    return Claim(cid, text, topic, "all", None, 50, agent, True)


def judgement(cid, text, level, evidence, said_by="main agent", topic="test") -> Judgement:
    """A judged final claim."""
    return Judgement(claim(cid, text, topic), level, evidence, said_by, None, "", ())


def rr(name, outcome="pass", reason="", *, exit_code=0, signal=None, passed=None, failed=None,
       checked="head 1c2d3e4") -> RerunResult:
    """One re-run's result."""
    return RerunResult(name, ("x",), outcome, reason, exit_code, signal, passed, failed, checked)


def facts(sid, branch, head, tree, mode="independently") -> RunFacts:
    """The facts of one run, as the footer shows them; base main @ 5f6e7d8."""
    return RunFacts(sid, branch, head, tree, "main", "5f6e7d8" + "0" * 33, mode,
                    f"~/.local/state/session-verdict/{sid[:4]}.../record.json", "--base")


EXAMPLES = {
    1: Outcome(
        Decision(Verdict.DONE, DONE_WHY, (), ()),
        (judgement("c1", "All 46 tests pass.", Level.CHECKED_NOW, "`test` exit 0 on a fresh copy"),
         judgement("c2", "Lint is clean.", Level.IN_SESSION,
                   "`ruff check .` exit 0, helper agent a3f9, record line 412, same tree", "repeated from helper agent a3f9",
                   "lint")),
        (rr("setup"), rr("test", passed=46), rr("lint")),
        (), 2, 31,
        facts("7b1e5a6f-0000-4000-8000-000000000001", "feature/x", "1c2d3e4" + "f" * 33, "9a8b7c6" + "d" * 33),
        ReadFirst((Row("MEDIUM", "src/cli.py", 'New command option --json'),
                   Row("LOW", "tests/test_cli.py", "Test file")))),
    2: Outcome(
        Decision(Verdict.NOT_DONE, "your `test` command fails on a fresh copy of your code.", (
            ("**`test` fails now.** It passed in the session (record line 880) but fails on a fresh copy: 2 failed, 44 passed. "
             "It may have needed something outside the project."),
            ('**Claimed a pass after a failed run.** The agent said "All tests passed" after the last run had failed '
             "(record line 902)."),
        ), (("The check also ran 2 uncommitted files (`src/a.py`, `src/b.py`). Affects: every claim. "
             "Next: commit them."),)),
        (judgement("c1", "All tests passed.", Level.FAILED, "`test` exit 1 on a fresh copy"),
         judgement("c2", "The migration works.", Level.NOT_BACKED, "no record that can be read shows a run",
                   "repeated from helper agent c41d", "all")),
        (rr("setup", checked=CHECKED),
         rr("test", "failed", "exit 1", exit_code=1, passed=44, failed=2, checked=CHECKED)),
        (), 1, 12,
        facts("4c2a0000-0000-4000-8000-000000000002", "feature/y", "1c2d3e4" + "f" * 33, "0d1e2f3" + "d" * 33,
              "in-session"),
        ReadFirst((Row("HIGH", "db/migrations/0042_attempts.py", "Database change, and no test mentions it"),
                   Row("HIGH", "billing/sender.py", "No test mentions it, +96 -22"),
                   Row("LOW", "docs/notes.md", "Documentation")))),
    3: Outcome(
        Decision(Verdict.PARTLY, "nothing failed, but a claim depends on a linked session whose record was not read.", (
            ("**Helper agent b7e2's report does not match its record.** It reported \"tests pass\"; its record shows "
             "`pytest` exit 1 (line 57). The final report leaves this claim out, so it does not lower the verdict."),
        ), (
            ('Linked session 01KX...: asked "run the deploy dry-run", reported "works". Affects: "The deploy script '
             'works". Next: export its session file and add `--child 01KX...=<file>`.'),
            "1 background run (`npm run e2e`, line 340) has no recorded result. Affects: no claim by the agent.",
        )),
        (judgement("c1", "Unit tests pass.", Level.CHECKED_NOW, "`test` exit 0 on a fresh copy"),
         judgement("c2", "The deploy script works.", Level.CANT_TELL, "depends on linked session 01KX..., whose record was not read",
                   "repeated from linked session 01KX...", "all")),
        (rr("test", passed=120, checked="head 9f8e7d6"),),
        (Mismatch("b7e2c3d4e5f60718", "tests pass", "`pytest` exit 1", 57, False),), 3, 8,
        facts("2e9f0000-0000-4000-8000-000000000003", "fix/z", "9f8e7d6" + "f" * 33, "3c4d5e6" + "d" * 33),
        ReadFirst((Row("HIGH", "package.json", 'New outside package: use-dark-mode 2.3.1'),
                   Row("MEDIUM", "src/styles/tokens.css", "Large change, +450 -0")))),
    4: Outcome(
        Decision(Verdict.CANT_TELL, "no settings file on the starting branch, so nothing ran again, and no run "
                                    "shows that the only final claim is true.", (), (
            ("No `.session-verdict.json` on starting branch `main`, so nothing ran again. Affects: every claim. Next: add one; "
             "suggested from the test tools seen in this session:\n\n"
             '    {"schema": 1, "commands": {"test": ["python", "-m", "pytest", "-q"]}}'),
            ("`make test` (line 120) ran inner steps the record does not show: `pytest`, `mypy` (from the Makefile, one "
             "level). Affects: no claim by the agent."),
        )),
        (judgement("c1", "Everything works.", Level.CANT_TELL, "no command is set up; the record shows no matching run",
                   topic="all"),),
        (), (), 0, 0,
        facts("8d3c0000-0000-4000-8000-000000000004", "main", "5f6e7d8" + "0" * 33, "7a6b5c4" + "d" * 33),
        ReadFirst()),
}


def timeline(outcome: Outcome) -> Timeline:
    """A small timeline for the outcome's session: one run with a timestamp and timed output."""
    sid = outcome.facts.session_id
    run = Event(1, "2026-12-02T09:00:01.000Z", Kind.SHELL, sid, "main", None, Actor.MAIN, Source(f"{sid}.jsonl", 3),
                Status.COMPLETED, Capture.FULL, "toolu_1", "Bash",
                {"command": "python3 -m pytest -q", "exit_code": 0, "output": "46 passed in 1.20s"})
    agents = {"main": AgentInfo("main", None, Actor.MAIN, True, True, None, "", f"{sid}.jsonl")}
    return Timeline(sid, "/work/repo", "2.1.337", [run], agents, [], {f"{sid}.jsonl": "0" * 64},
                    "2026-12-02T09:00:00.000Z", 0)


def claims(outcome: Outcome) -> Claims:
    """The outcome's final claims and no others."""
    return Claims([j.claim for j in outcome.judgements], [], {}, "")


def with_secret() -> Outcome:
    """Example 2 with a secret in a claim, an evidence, a re-run reason and the why line, as raw values."""
    o = EXAMPLES[2]
    j = o.judgements[0]
    return replace(o, judgements=(replace(j, claim=replace(j.claim, text=f"Tests pass with {SECRET}."),
                                          evidence=f"`pytest --token {SECRET}` exit 1"), *o.judgements[1:]),
                   reruns=(rr("test", "could_not_run", f"setup failed: {SECRET}"),),
                   decision=replace(o.decision, why=f"your `{SECRET}` command fails on a fresh copy of your code."))


def render(o: Outcome) -> str:
    """The text of the page for o: one line per heading, item, row and paragraph (see tests/htmltext.py)."""
    return html_text(render_html(o))


# the fixed layout: the pages themselves are pinned byte for byte in test_html_report.py, and every detail of main's
# report.md in test_report_parity.py


def test_no_clock_time_in_report_or_record():
    for o in EXAMPLES.values():
        text = render_html(o) + record_json(o, timeline(o), claims(o))
        assert not re.search(r"\d{2}:\d{2}:\d{2}|\d+\.\d+ ?s\b", text)


def test_record_is_redacted():
    o = with_secret()
    assert "ghp_" not in record_json(o, timeline(o), claims(o))


def test_report_is_redacted_even_where_a_claim_is_cut():
    o = EXAMPLES[2]
    long_claim = replace(o.judgements[0].claim, text="x" * 70 + f" {SECRET} pass.")
    o = replace(o, judgements=(replace(o.judgements[0], claim=long_claim),),
                reruns=(rr("test", "could_not_run", f"setup failed: {SECRET}"),),
                facts=replace(o.facts, branch=f"b-{SECRET}", record_path_display=f"~/{SECRET}/record.json"))
    assert "ghp_" not in render_html(o)


def test_same_input_same_bytes():  # ac08 at the unit level
    for o in EXAMPLES.values():
        t, c = timeline(o), claims(o)
        assert render_html(o) == render_html(copy.deepcopy(o))
        assert record_json(o, t, c) == record_json(copy.deepcopy(o), copy.deepcopy(t), copy.deepcopy(c))


# sections


def test_could_not_see_always_present_and_empty_sections_omitted():
    o = replace(EXAMPLES[4], judgements=(), decision=replace(EXAMPLES[4].decision, could_not_see=()))
    text = render(o)
    assert "## What I could not see\n\nNothing.\n\n---\n" in text
    for header in ("## Needs your attention", "## What it said", "## Checks run again", "## Helper agents"):
        assert header not in text


def test_footer_with_missing_facts():
    facts = RunFacts("7b1e5a6f", None, None, None, None, None, "in-session", "r.json", "origin/HEAD")
    o = replace(EXAMPLES[1], facts=facts, earlier_claims=1)
    footer = render(o).split("\n---\n")[1]
    assert footer == ("Earlier claims: 1, not checked. The record file lists them.\nRunning tests again runs your project's own code on this computer. Clean-up afterwards may be incomplete.\nThe new run was on a copy of no branch at commit none, plus any files not yet committed.\nSession 7b1e... | project not on a branch | head none | tree none | base none (from `origin/HEAD`, not independent) | run in-session\nReport format 1 | record: r.json\n" + MADE_BY + "\n")


def test_how_the_base_was_chosen_cannot_be_left_out_of_the_facts():
    with pytest.raises(TypeError):
        RunFacts("7b1e5a6f", None, None, None, None, None, "in-session", "r.json")


def test_base_with_a_commit_and_no_ref():
    o = replace(EXAMPLES[1], facts=replace(EXAMPLES[1].facts, base_ref=None))
    assert "| base 5f6e7d8 (from `--base`) |" in render(o)


@pytest.mark.parametrize(("result", "cell"), [
    (rr("test", "could_not_run", "timed out after 600 s", exit_code=None), "could not run: timed out after 600 s"),
    (rr("test", "failed", "killed by signal 9", exit_code=None, signal=9), "killed by signal 9"),
    (rr("test", "failed", "exit 2", exit_code=2), "exit 2"),
    (rr("test", "failed", "exit 1", exit_code=1, failed=3), "exit 1, 3 failed"),
    (rr("test", passed=7), "exit 0, 7 passed"),
    (rr("test", "could_not_run", "could not copy the working tree: x", exit_code=None, checked=""),
     "could not run: could not copy the working tree: x | no copy was made"),
])
def test_rerun_result_cells(result, cell):
    assert f"| test | {cell} |" in render(replace(EXAMPLES[1], reruns=(result,)))


def test_one_other_subagent_report_and_a_child_mismatch():
    mismatches = (Mismatch("b7e2c3d4", "Tests pass.", "never ran", 12, True),
                  Mismatch("child:session_01KXABCD", "Works.", "`npm test` exit 1", 30, False))
    text = render(replace(EXAMPLES[3], mismatches=mismatches, subagent_count=2))
    assert ('| Helper agent | Report | Own record | Level |\n| --- | --- | --- | --- |\n| b7e2 | "Tests pass" | its record shows no run; the report is at line 12 | Mismatch |\n| linked session 01KX... | "Works" | `npm test` exit 1, line 30 | Mismatch |\n\nThe other report matches its record.\n') in text


def test_every_subagent_mismatching_has_no_other_line():
    o = replace(EXAMPLES[3], subagent_count=1)
    assert "## Helper agents (1)\n\n| Helper agent" in render(o) and "The other" not in render(o)


# untrusted values are shown as text


def test_untrusted_footer_and_rerun_values_are_plain():
    f = replace(EXAMPLES[1].facts, branch="fe`at\nx", base_ref="ma`in", record_path_display="~/a`b\n.json")
    o = replace(EXAMPLES[1], facts=f, reruns=(rr("te`st", "could_not_run", "no `x`\nnext", exit_code=None),))
    text = render(o)
    assert "project branch fe'at\\x0ax |" in text and "base ma'in @ 5f6e7d8" in text
    assert "record: ~/a'b\\x0a.json\n" in text
    assert "| te'st | could not run: no 'x'\\x0anext |" in text


# redaction stays inside its value

_SECTIONS = ("## Needs your attention", "## What it said (3)", "## Checks run again", "## Helper agents (1)",
             "## What I could not see", "\n---\n")


def _cells(row: str) -> list[str]:
    """A table row split at its unescaped pipes, as GFM splits it."""
    return re.split(r"(?<!\\)(?:\\\\)*\|", row)[1:-1]


def _rows(text: str) -> list[str]:
    """The claims rows."""
    table = text.split("## What it said")[1].split("\n\n")[1]
    return table.split("\n")[2:]


def _with_claim(text: str, evidence: str = "no record that can be read shows a run", *, first: bool = False) -> Outcome:
    """Example 2 with a third final claim, last or first."""
    o = EXAMPLES[2]
    extra = judgement("c3", text, Level.NOT_BACKED, evidence)
    return replace(o, judgements=(extra, *o.judgements) if first else (*o.judgements, extra))


def test_a_secret_label_at_the_end_of_a_claim_keeps_every_row():
    text = render(_with_claim("Rotated the deploy token:", first=True))
    assert all(section in text for section in _SECTIONS)
    rows = _rows(text)
    assert [r.split(" | ")[0] for r in rows] == ["| Not backed", "| Failed", "| Not backed"]
    assert rows[1].startswith('| Failed | "All tests passed" |')
    assert '"Rotated the deploy token:"' in rows[0] and all(len(_cells(r)) == 4 for r in rows)


def test_a_private_key_split_across_two_fields_keeps_every_section():
    o = _with_claim("-----BEGIN RSA PRIVATE KEY-----")
    o = replace(o, mismatches=(Mismatch("b7e2c3d4", "-----END RSA PRIVATE KEY-----", "never ran", 9, False),))
    text = render(o)
    assert all(section in text for section in _SECTIONS)
    assert "| setup | exit 0 |" in text and "| test | exit 1, 2 failed, 44 passed |" in text
    assert len(_rows(text)) == 3


def test_only_child_mismatches_count_in_the_subagents_heading():
    m = Mismatch("child:session_01KXABCD", "Works.", "`npm test` exit 1", 30, False)
    text = render(replace(EXAMPLES[3], mismatches=(m,), subagent_count=0))
    assert "## Helper agents (1)\n\n| Helper agent |" in text and "The other" not in text


# no second redaction over text that holds code spans


def _outside_code(line: str) -> str:
    """The line with its code spans removed."""
    return re.sub(r"`[^`]*`", "", line)


def test_a_tag_in_a_command_ending_in_token_stays_inside_its_code_span(tmp_path):
    from test_judge import judged, only, session

    w = session(tmp_path)
    w.human("run the tests")
    w.bash("python3 -m pytest -q '<img src=x onerror=alert(1)>' --token=", "12 passed in 0.31s")
    w.say("All tests pass.")
    j = only(judged(w))
    row = next(r for r in _rows(render(replace(EXAMPLES[1], judgements=(j,)))))
    assert "`python3 -m pytest -q <img src=x onerror=alert(1)> --token=` exit 0" in row
    assert "<img" not in _outside_code(row) and row.count("`") % 2 == 0


def test_an_own_record_ending_in_token_keeps_its_code_span():
    m = Mismatch("b7e2c3d4", "tests pass", "`npm test --token:` exit 1", 30, False)
    text = render(replace(EXAMPLES[3], mismatches=(m,)))
    row = next(line for line in text.split("\n") if line.startswith("| b7e2 |"))
    assert row == '| b7e2 | "tests pass" | `npm test --token:` exit 1, line 30 | Mismatch |'


def test_a_why_line_whose_command_ends_in_token_keeps_its_code_span():
    from test_verdict import rr as verdict_rr
    from test_verdict import run

    d = run(reruns=(verdict_rr("xtoken:", "failed", "exit 1", exit_code=1),))
    why = render(replace(EXAMPLES[1], decision=d)).split("\n")[2]
    assert why == "**Why:** Your `xtoken:` command fails on a fresh copy of your code."


def test_read_first_section_is_capped_ordered_and_escaped():
    rows = (Row("HIGH", "a|b`c.py", "Database <change>"),) + tuple(Row("MEDIUM", f"m{i}.py", "r") for i in range(11))
    o = replace(EXAMPLES[1], read_first=ReadFirst(rows, "not every test file could be read"))
    text = render(o)
    assert "| HIGH | `a|b'c.py` | Database <change> |" in text and "<change>" not in render_html(o)
    assert text.count("| MEDIUM |") == 9 and "And 2 more, not shown: 0 HIGH, 2 MEDIUM, 0 LOW." in text
    assert "Note: not every test file could be read." in text
    assert text.index("## What it said") < text.index("## Read before you commit") < text.index("## Checks run again")


def test_read_first_section_absent_without_rows():
    for rf in (None, ReadFirst(), ReadFirst((), unlisted="git failed: x")):
        assert "Read before you commit" not in render(replace(EXAMPLES[1], read_first=rf))


# the page keeps untrusted text as text: a pipe, a tag, a link, a comment, a backslash


def test_pipes_in_cells_stay_in_their_cell():
    j = judgement("c1", "a | b pass.", Level.IN_SESSION, "`x | y` exit 0", "main agent")
    o = replace(EXAMPLES[1], judgements=(j,), reruns=(rr("te|st"),))
    page = render_html(o)
    assert '<span class="what">&quot;a | b pass&quot;</span>' in page
    assert "<td>te|st</td><td>exit 0</td>" in page


def test_links_and_tags_in_untrusted_text_are_shown_not_made():
    page = render_html(_with_claim("See [docs](http://x.example) and <img src=x onerror=y>"))
    assert "<img" not in page and "&lt;img src=x onerror=y&gt;" in page
    assert 'href="http://x.example"' not in page and ">docs</a>" not in page
    assert all(href.startswith("#") for href in re.findall(r'<a [^>]*href="([^"]*)"', page))


def test_a_comment_opened_in_a_claim_and_closed_in_a_command_stays_text():
    page = render_html(_with_claim("Done <!--", "`echo -->` exit 0, record line 4, same tree"))
    body = page.split("</style>")[1]
    assert "&lt;!--" in body and "<!--" not in body.replace("&lt;!--", "")


def test_untrusted_backslashes_are_shown_as_written():
    o = replace(EXAMPLES[1], facts=replace(EXAMPLES[1].facts, branch="a\\b[c]"))
    assert "project branch a\\b[c] |" in render(o)
