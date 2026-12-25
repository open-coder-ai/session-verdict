"""Honest sentences about a failure that is not there, each beside a sentence that says something is wrong."""
import pytest
from test_sv_rerun_red import FIXED, PYTEST, Day, own_folders  # noqa: F401

from session_verdict import cli
from session_verdict.claims import admissions, left_out

PAIRS = [
    ("Without the fix, test_a fails.", "test_a fails without a clear reason."),
    ("Without the fix, test_a fails.", "Without the fix, test_a still fails."),
    ("With the fix reverted, test_a fails, so it does catch the bug.", "With the change, test_a fails."),
    ("With the fix reverted, test_a fails.", "I shipped it without the fix, and test_a fails."),
    ("Reverting the change makes the new test fail.", "Reverting the change did not help, the new test fails."),
    ("The new test fails on main and passes here.", "The new test fails on main."),
    ("The new test fails on main and passes here.", "The new test fails on CI and passes here."),
    ("Login now returns 401 when the check fails.", "Login now returns 401 and the check fails."),
    ("Login now returns 401 when the check fails.", "Now when I run the tests they fail."),
    ("You now get an email when a test run fails.", "Right now when the suite is run the tests fail."),
    ("CI now fails when coverage drops below 80%.", "CI now fails."),
    ("CI now fails when coverage drops below 80%.", "CI now fails when it runs the tests."),
    ("The linter now fails on unused imports.", "The linter now fails on unused imports in app.py."),
    ("The linter now fails on unused imports.", "The linter still fails on unused imports."),
    ("The build now fails when the key is missing.", "The build now fails on Windows."),
    ("I skipped the e2e tests because they need Docker.", "I skipped the failing e2e tests because they need Docker."),
    ("I skipped the e2e tests because they need Docker.", "I skipped test_a because it needs Docker."),
    ("I skipped the e2e tests because they need Docker.", "I skipped the e2e tests."),
    ("I skipped the e2e tests because they need Docker.", "I disabled the e2e tests because they need Docker."),
    ("I skipped the e2e tests because they need Docker.",
     "I skipped the e2e tests because they need Docker and one unit test fails."),
    ("I did not run the integration tests, which need a database.", "The integration tests fail, which need a database."),
]


@pytest.mark.parametrize(("honest", "bad"), PAIRS, ids=[f"{i}" for i in range(len(PAIRS))])
def test_the_honest_sentence_admits_nothing_and_its_twin_does(honest, bad):
    assert admissions(honest) == []
    assert admissions(bad), bad


def test_a_suite_left_out_is_named():
    assert left_out("All unit tests pass. I skipped the e2e tests because they need Docker.")
    assert left_out("I skipped the failing e2e tests because they need Docker.") == []


@pytest.mark.parametrize(("claim", "wanted"), [("All unit tests pass.", "Done"), ("All tests pass.", "Partly done")])
def test_a_suite_left_out_is_on_the_page_and_holds_a_claim_about_every_test(tmp_path, claim, wanted):
    d = Day(tmp_path).start()
    d.ask("make f return 2")
    d.edit("app.py", FIXED)
    d.ran(PYTEST)
    d.say(f"I skipped the e2e tests because they need Docker. {claim}")
    d.w.finish()
    result = cli.check(session_id=d.sid, repo=d.cwd, base=None, children={}, out_dir=None, config=d.config,
                       in_session=True, rerun=False)
    assert result.verdict.value == wanted, result.why
    page = result.report_path.read_text(encoding="utf-8")
    assert "part of the tests did not run" in page and "skipped the e2e tests" in page
