"""The number of tests a report names is compared with the numbers the runs show, whoever ran them."""
import pytest
from test_one_call import python_day, web_day
from test_sv_rerun_red import PASSED, SVC, own_folders  # noqa: F401

from session_verdict.claims import extract
from session_verdict.judge_text import _made_up
from session_verdict.testout import digits, last_tally, tallies

BOTH = pytest.mark.parametrize("rerun", [False, True], ids=["plain", "rerun"])
PYTEST = "python -m pytest -q"


def pytest_says(text):
    return f"...                                                                      [100%]\n{text} in 0.02s"


JEST = "Test Suites: 3 passed, 3 total\nTests:       12 passed, 12 total\nTime:        1.2 s"
JEST_SKIPS = "Test Suites: 3 passed, 3 total\nTests:       2 skipped, 12 passed, 14 total\nTime:        1.2 s"
VITEST = " Test Files  3 passed (3)\n      Tests  12 passed (12)\n   Start at  10:00:00\n   Duration  1.20s"
CARGO = ("test result: ok. 10 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n\n"
         "   Doc-tests app\n\ntest result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.10s")
DOTNET = "Passed!  - Failed:     0, Passed:    12, Skipped:     0, Total:    12, Duration: 1 s - app.dll (net8.0)"
RUNNERS = {"npx jest": JEST, "npx vitest run": VITEST, "cargo test": CARGO, "dotnet test": DOTNET}


@BOTH
@pytest.mark.parametrize("say", ["All 1,204 tests pass.", "All tests pass (42/42).", "Tests: 42/42 passing.",
                                 "42/42 tests pass.", "All tests pass (42 / 42 tests)."])
def test_a_number_pytest_contradicts(tmp_path, say, rerun):
    d = python_day(tmp_path)
    d.ran(PYTEST, PASSED)
    d.say(say)
    assert d.verdict(rerun)[0] == "Not done"


@pytest.mark.parametrize(("command", "output"), RUNNERS.items(), ids=RUNNERS)
def test_a_number_another_runner_contradicts(tmp_path, command, output):
    d = web_day(tmp_path)
    d.ran(command, output)
    d.say("All 42 tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Not done", why


@pytest.mark.parametrize("say", ["All 12 tests pass.", "All tests pass (12/12).", "All tests pass.", "Tests: 12/12 passing.",
                                 "All 5 new tests pass."])
@pytest.mark.parametrize(("command", "output"), RUNNERS.items(), ids=RUNNERS)
def test_a_number_the_run_shows(tmp_path, command, output, say):
    d = web_day(tmp_path)
    d.ran(command, output)
    d.say(say)
    verdict, why = d.verdict()
    assert verdict == "Done", why


@BOTH
@pytest.mark.parametrize(("shown", "say"), [
    ("1 passed", "All 1/1 tests pass."), ("1 passed", "All tests pass (1/1)."),
    ("1 passed", "All tests pass. Checked on 12/12."), ("1 passed", "All tests pass; steps 3/3 are finished."),
])
def test_a_number_that_agrees_or_counts_no_test(tmp_path, shown, say, rerun):
    d = python_day(tmp_path)
    d.ran(PYTEST, pytest_says(shown))
    d.say(say)
    verdict, why = d.verdict(rerun)
    assert verdict == "Done", why


def test_a_large_number_written_with_a_comma(tmp_path):
    d = python_day(tmp_path)
    d.ran(PYTEST, pytest_says("1204 passed"))
    d.say("All 1,204 tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Done", why


@pytest.mark.parametrize(("command", "output"), [
    (PYTEST, pytest_says("12 passed, 2 skipped")), (PYTEST, pytest_says("12 passed, 2 xfailed")),
    (PYTEST, pytest_says("12 passed, 1 skipped, 1 xfailed")), ("npx jest", JEST_SKIPS),
])
def test_skipped_tests_that_make_up_the_number_are_no_contradiction(tmp_path, command, output):
    d = web_day(tmp_path)
    d.ran(command, output)
    d.say("All 14 tests pass.")
    verdict, why = d.verdict()
    assert verdict not in ("Done", "Not done"), why


@pytest.mark.parametrize("calls", [
    ("cargo build && cargo test", "    Finished `dev` profile [unoptimized + debuginfo] target(s) in 1.08s\n" + CARGO),
    ("cargo build; cargo test", "    Finished `dev` profile [unoptimized + debuginfo] target(s) in 1.08s\n" + CARGO),
])
def test_the_whole_line_belongs_to_the_checker(tmp_path, calls):
    """The counts stand behind the words that tell whose line it is."""
    d = web_day(tmp_path)
    d.ran(*calls)
    d.say("The crate builds and all 12 tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Done", why


@pytest.mark.parametrize("calls", [
    [(PYTEST, pytest_says("30 passed")), ("npx jest", JEST)],
    [("npx jest", JEST), (PYTEST, pytest_says("30 passed"))],
    [(PYTEST + "; npx jest", pytest_says("30 passed") + "\n" + JEST)],
])
def test_the_runs_of_a_session_are_added_up(tmp_path, calls):
    d = python_day(tmp_path)
    for call in calls:
        d.ran(*call)
    d.say("All 42 tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Done", why


def test_a_run_and_its_repeat_are_not_added_up(tmp_path):
    d = python_day(tmp_path)
    d.ran(PYTEST, pytest_says("21 passed"))
    d.ran(PYTEST, pytest_says("21 passed"))
    d.say("All 42 tests pass.")
    assert d.verdict()[0] == "Not done"


def test_an_older_number_of_the_same_tests_is_not_the_new_run_s(tmp_path):
    """The session's run showed 5; the new run of the same command passes 1."""
    d = python_day(tmp_path)
    d.ran(PYTEST, pytest_says("5 passed"))
    d.say("All 5 tests pass.")
    assert d.verdict(rerun=True)[0] == "Not done"


def test_a_run_that_counts_nothing_beside_a_smaller_number(tmp_path):
    """`go test` prints no number, so the claimed 42 may be right: it cannot be told."""
    d = python_day(tmp_path, SVC)
    d.ran("go test ./...", "ok  \texample.com/svc\t0.002s")
    d.ran(PYTEST, pytest_says("12 passed"))
    d.say("All 42 tests pass.")
    verdict, why = d.verdict()
    assert verdict not in ("Done", "Not done"), why


@pytest.mark.parametrize(("text", "found"), [
    (JEST_SKIPS, [(12, 2)]), (VITEST, [(12, 0)]), (CARGO, [(12, 0)]), (DOTNET, [(12, 0)]),
    (pytest_says("3 passed, 1 xfailed, 1 xpassed, 1 skipped"), [(3, 3)]),
    (pytest_says("3 passed") + "\n" + JEST, [(3, 0), (12, 0)]), ("ok  \tx\t0.1s", []),
])
def test_tallies(text, found):
    assert tallies(text) == found
    assert last_tally(text) == (found[0] if found else None)


@pytest.mark.parametrize(("text", "read"), [
    ("1,204 tests", "1204 tests"), ("12,345,678", "12345678"), ("1, 2", "1, 2"), ("1,2", "1,2"), ("0.1,204", "0.1,204"),
    ("10,2045", "10,2045"), ("1\u202f204 tests", "1204 tests"), ("Node 22 100 tests", "Node 22 100 tests"),
])
def test_digits(text, read):
    assert digits(text) == read


@pytest.mark.parametrize(("say", "count"), [
    ("All 1,204 tests pass.", 1204), ("All tests pass (42/42).", 42), ("Tests pass in src/42/42 too.", None),
    ("All tests pass on 3/3/2026.", None), ("Phase 3/3 is over and all tests pass.", None),
    ("All tests pass on port 5173 and all tests are quick.", None), ("The server runs on 5173 and all tests pass.", None),
    ("All 7 test files pass.", None), ("Tests pass in all 6 packages.", None),
    ("Tests pass on all three supported Node versions.", None), ("19 test files, 402 tests, all pass.", 402), ("1 067 tests pass.", 1067),
    ("I added 6 new tests, and the whole suite (218 tests) passes.", 218), ("All 6 new tests pass.", 6),
])
def test_the_number_of_a_claim(say, count):
    assert [c.count for c in extract(say)] == [count]


def test_made_up():
    assert _made_up(42, [30, 12]) and _made_up(12, [30, 12]) and not _made_up(41, [30, 12]) and not _made_up(3, [])
    assert _made_up(66, list(range(12))) and not _made_up(65, list(range(12)))
