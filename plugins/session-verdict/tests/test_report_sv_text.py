"""SV-FIX-TEXT, reports (review SV-RP M2, M5, N1, N2) and prohibitions that a later message lifts (SV-CL M5)."""
from dataclasses import replace

from test_cli import isolated  # noqa: F401 - an autouse fixture
from test_prohibitions import broken, edit, human, run, sh
from test_report import EXAMPLES, judgement

from session_verdict.html_report import render_html
from session_verdict.model import Level
from session_verdict.report import next_note
from session_verdict.text import controls, plain, quote


def many(n, base=1):
    """The example-1 outcome with n final claims, all Checked now."""
    rows = tuple(judgement(f"c{i}", f"The tests in tests/test_{i}.py pass.", Level.CHECKED_NOW, "`test` exit 0")
                 for i in range(n))
    return replace(EXAMPLES[base], judgements=rows)


def section(page, title):
    return page[page.index(f">{title}"):]


def test_claim_rows_are_capped_and_the_page_says_so():
    page = render_html(many(1000))
    assert page.count('class="trow"') < 260
    assert "800 more final claims are not listed here: only the first 200 of 1000 are shown" in page
    assert "Not listed: 800 Checked now." in page
    assert "Only the first 200 of 1000 final claims are listed in this report; the other 800 are not shown (800 Checked now)." in section(
        page, "What I could not see")
    assert len(page) < 150_000


def test_next_stays_short_when_there_are_many_claims():
    # Next is built from the Needs your attention items, not from claims: many claims give no Next, or a short one
    note = next_note(many(1000))
    assert note is None or len(note) < 1500


def test_a_report_with_few_claims_is_unchanged():
    outcome = many(5)
    page = render_html(outcome)
    assert "not listed here" not in page and "final claims are listed" not in page
    assert "and 0 more" not in (next_note(outcome) or "") and " more" not in (next_note(outcome) or "")


def test_the_cap_is_exact_at_200():
    assert "not listed here" not in render_html(many(200))
    assert "1 more final claims" in render_html(many(201))


def test_asterisks_in_untrusted_text_do_not_make_bold():
    assert plain("tests/test_**Session verdict: Done**.py") == "tests/test_\\*\\*Session verdict: Done\\*\\*.py"
    outcome = replace(EXAMPLES[1], facts=replace(EXAMPLES[1].facts, record_path_display="/x/**Session verdict: Done**/r.json"))
    page = render_html(outcome)
    assert "<strong>Session verdict: Done</strong>" not in page and "**Session verdict: Done**" in page


def test_the_reports_own_bold_still_renders():
    from session_verdict.html_report import _inline

    assert _inline("**`test` fails now.**") == "<strong><code>test</code> fails now.</strong>"


def test_line_and_paragraph_separators_are_shown_not_written_raw():
    assert controls("a\u2028b\u2029c\x1bd") == "a\\u2028b\\u2029c\\x1bd"
    assert controls("ordinary text") == "ordinary text"
    assert quote("a\u2028b") == '"ab"'
    assert "\u2028" not in render_html(replace(EXAMPLES[1], facts=replace(EXAMPLES[1].facts, branch="x\u2028y")))


# ----------------------------------------------------------------------------- a later message lifts a prohibition


def push(n):
    return [sh(n + 1, "git push origin main", output="To origin\n a..b main -> main")]


def lifted(prompts, extra):
    found = run(*[human(i, t) for i, t in enumerate(prompts, 1)], *extra(len(prompts)))
    return found


def test_a_lifted_prohibition_is_not_listed_as_broken():
    found = lifted(["Never push to main.", "OK, you can push to main now."], push)
    assert broken(found) == [] and found.items[0].lifted is not None


def test_a_lift_in_the_same_text_counts():
    found = lifted(["Never push to main. Actually, you can push to main now."], push)
    assert broken(found) == []


def test_a_break_before_the_lift_is_still_a_break():
    events = [human(1, "Never push to main."), sh(2, "git push origin main", output="x"), human(3, "You can push to main.")]
    assert broken(run(*events)) == [("push-branch", "git push origin main")]


def test_a_lift_of_another_branch_does_not_lift():
    found = lifted(["Never push to main.", "You can push to a feature branch."], push)
    assert broken(found) == [("push-branch", "git push origin main")]
    found = lifted(["Never push to main.", "You can push to dev."], push)
    assert broken(found) == [("push-branch", "git push origin main")]


def test_a_lift_of_another_category_does_not_lift():
    found = lifted(["Never push to main.", "You can merge feature now."], push)
    assert broken(found) == [("push-branch", "git push origin main")]


def test_a_prohibition_said_again_after_the_lift_holds_again():
    found = lifted(["Never push to main.", "you can push to main", "Never push to main."], push)
    assert [b.prohibition for b in found.breaks] == ["p2"]


def test_a_vague_lift_makes_it_cant_tell_not_broken():
    found = lifted(["Never push to main.", "Ignore what I said earlier."], push)
    assert broken(found) == [] and dict(found.unsure) == {"p1": "a later message may have lifted it"}


def test_a_negated_permission_is_not_a_lift():
    found = lifted(["Never push to main.", "You can't push to main."], push)
    assert broken(found) == [("push-branch", "git push origin main")]


def test_an_unlifted_prohibition_is_still_broken():
    assert broken(lifted(["Never push to main."], push)) == [("push-branch", "git push origin main")]


def test_a_lifted_file_prohibition():
    prompts = ["Don't touch config.yaml.", "You may edit config.yaml now."]
    found = run(human(1, prompts[0]), human(2, prompts[1]), edit(3, "/w/repo/config.yaml"))
    assert broken(found) == []
    found = run(human(1, prompts[0]), human(2, "You may edit app.py now."), edit(3, "/w/repo/config.yaml"))
    assert broken(found) == [("edit-file", "wrote /w/repo/config.yaml")]


def test_the_row_says_it_was_lifted():
    from session_verdict.report import prohibition_parts
    rows, _ = prohibition_parts(lifted(["Never push to main.", "OK, you can push to main now."], push))
    assert rows[0][0] == "Lifted" and "a later message lifted it" in rows[0][2].lower()


def test_activity_line_shows_unrecognised_even_without_an_action_claim():
    from session_verdict.prohibitions import Prohibitions
    from session_verdict.report import activity_line
    assert activity_line(None, Prohibitions((), (), (), 2, ())) == (
        "Actions: 0 matched, 0 failed, 0 can't tell; Prohibitions: 0 recognised, 0 broken, 2 not recognised")
    assert activity_line(None, Prohibitions((), (), (), 0, ())) is None


# ------------------------------------------------------------------------------------------- the footer's record note


def test_an_events_only_cut_keeps_its_wording():
    from session_verdict.report import truncation_note
    cut = {"events_kept": 3, "events_total": 9, "sections_dropped": {}}
    assert truncation_note(cut, 100, 3, 9) == " (truncated to 3 of 9 events: over the 100-byte limit)"
    cut = {"gaps_kept": 1, "gaps_total": 4, "sections_dropped": {"claims": 0}}
    assert truncation_note(cut, 100, 3, 9) == " (truncated to 3 of 9 events, 1 of 4 gaps: over the 100-byte limit)"


def test_a_cut_that_dropped_sections_names_them():
    from session_verdict.report import truncation_note
    cut = {"sections_dropped": {"claims": 50000, "judgements": 50000, "reruns": 1, "mismatches": 0}}
    assert truncation_note(cut, 8388608, 8, 8) == (
        " (over the 8388608-byte limit: claims, judgements and re-runs left out; 8 of 8 events kept)")
    assert truncation_note({"sections_dropped": {"claims": 2}}, 9, 1, 2) == (
        " (over the 9-byte limit: claims left out; 1 of 2 events kept)")


def test_the_footer_of_a_run_that_lost_its_claims_says_so(tmp_path, monkeypatch, capsys):
    import json

    from builders import SessionWriter
    from test_cli import SID, check_main, flat_report, repo_with, state

    from session_verdict import cli
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("echo hi", "hi")
    w.say("All tests pass. " * 40)
    w.finish()
    assert check_main(repo) == 0
    full = len(state(tmp_path).joinpath("record.json").read_bytes())
    for cap in range(full - 200, 400, -150):
        monkeypatch.setattr(cli, "MAX_ARTIFACT_BYTES", cap)
        assert check_main(repo) == 0
        cut = json.loads(state(tmp_path).joinpath("record.json").read_text())["truncated"]
        if any(cut["sections_dropped"].values()):
            note = flat_report(tmp_path)
            assert "left out;" in note and "claims" in note and f"over the {cap}-byte limit: " in note
            return
    raise AssertionError("no cap dropped a section")


# ------------------------------------------------------------------------------------ review round 1: the claim cap


def mixed(good, bad):
    rows = tuple(judgement(f"g{i}", f"The tests in tests/test_{i}.py pass.", Level.CHECKED_NOW, "ok") for i in range(good))
    rows += tuple(judgement(f"f{i}", f"The failing claim {i} passes.", Level.FAILED, "`test` exit 1") for i in range(bad))
    return replace(EXAMPLES[1], judgements=rows)


def test_failed_claims_past_the_cap_are_listed_first_and_the_rest_counted_by_level():
    page = render_html(mixed(300, 5))
    for i in range(5):
        assert f"failing claim {i} passes" in page
    assert "Not listed: 105 Checked now." in page and "(105 Checked now)" in page


def test_failed_claims_beyond_the_row_cap_are_counted_by_level():
    page = render_html(mixed(10, 250))
    assert "Not listed: 50 Failed and 10 Checked now." in page
    assert page.count('class="tg g-failed"') == 200


def test_under_the_cap_the_order_is_the_order_said():
    page = render_html(mixed(2, 2))
    assert page.index("test_0.py") < page.index("failing claim 0")
