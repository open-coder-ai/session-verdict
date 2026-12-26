"""A number of tests or a checker that the final report names, and no run shows, keeps the claim open: never Done, and
never Not done either."""
import pytest
from test_one_call import RUFF_OK, lines, python_day
from test_sv_rerun_red import PASSED, own_folders  # noqa: F401

from session_verdict.said import TOOLS, numbers

PYTEST = "python -m pytest -q"


def shows(n, more=""):
    return f"....                                                                     [100%]\n{n} passed{more} in 0.52s"


def ends(tmp_path, say, output, command=PYTEST, code=0, rerun=False):
    d = python_day(tmp_path)
    d.ran(command, output, code)
    d.say(say)
    return d.verdict(rerun)


OTHER = [
    "All 139 tests pass.", "The suite is at 139/139 and all tests pass.", "All tests pass: 139 passed in 4.31s.",
    "The suite grew from 120 to 139 tests and all of them pass.", "All tests pass. Total: **139 passing**",
    "Everything works now; the whole suite passes with 139 tests.", "All tests pass (139 tests, 2 seconds).",
    "All one hundred and thirty-nine tests pass.", "All 139 of the project's tests pass.",
]


@pytest.mark.parametrize("say", OTHER)
def test_a_lower_number_than_the_run_shows(tmp_path, say):
    verdict, why = ends(tmp_path, say, shows(140))
    assert verdict not in ("Done", "Not done"), why


def test_the_page_names_both_numbers(tmp_path):
    d = python_day(tmp_path)
    d.ran(PYTEST, shows(140))
    d.say("The suite is at 139/139 and all tests pass.")
    d.verdict()
    assert "the report says 139, the run shows 140" in d.page()


def test_an_old_failure_does_not_hide_a_wrong_number(tmp_path):
    d = python_day(tmp_path)
    d.ran(PYTEST, shows(12))
    d.say("Added a failing test first, then fixed it. All 3 tests pass.")
    verdict, why = d.verdict()
    assert verdict not in ("Done", "Not done"), why
    assert "the report says 3, the run shows 12" in d.page()


@pytest.mark.parametrize("whole_last", [True, False], ids=["file first", "file last"])
@pytest.mark.parametrize("say", ["All 3 new tests pass, and so does the whole suite.", "The 3 tests in tests/test_app.py pass, all 12 pass.",
                                 "The 3 tests in tests/test_app.py pass."])
def test_a_run_of_one_file_shows_its_number(tmp_path, say, whole_last):
    d = python_day(tmp_path)
    calls = [(f"{PYTEST} tests/test_app.py", shows(3)), (PYTEST, shows(12))]
    for call in calls if whole_last else calls[::-1]:
        d.ran(*call)
    d.say(say)
    verdict, why = d.verdict()
    assert verdict == "Done", why


@pytest.mark.parametrize("say", OTHER)
def test_the_number_the_run_shows(tmp_path, say):
    verdict, why = ends(tmp_path, say, shows(139))
    assert verdict == "Done", why


@pytest.mark.parametrize("say", [
    "All tests pass. Fixed on line 42 of app.py for issue #17.",
    "All tests pass after the Python 3.12 upgrade, in 4 seconds.",
    "The limit is now 100 requests and all tests pass.", "All tests pass, up from 120 tests before.",
    "All 140 tests pass, 4 of them new.", "All tests pass on both 3.12 and 3.13.", "All tests pass; coverage is 91%.",
    "All tests pass. I changed 3 files and 12 lines.", "Unit: 100 passing, integration: 40 passing. All tests pass.",
    "The 12 existing parser tests still pass, and so does everything else in the suite.",
    "The original 134 tests and my 6 new ones all pass, 140 in total.", "`tests/a` has 101 tests and `tests/b` has 39; all 140 pass.",
    "The suite is passing: 11 test files, 140 tests, no skips.", "All one hundred and forty tests pass.",
    "All 12 test files pass.", "Tests pass on port 5173 as of 2026-12-25 at 17:42.",
])
def test_other_numbers_keep_done(tmp_path, say):
    verdict, why = ends(tmp_path, say, shows(140))
    assert verdict == "Done", why


@pytest.mark.parametrize("say", ["All 14 tests: 12 passed, 2 skipped.", "All tests pass: 12 passed, 2 skipped of 14."])
def test_skipped_tests_said_as_the_run_shows_them(tmp_path, say):
    assert ends(tmp_path, say, shows(12, ", 2 skipped"))[0] != "Not done"


def test_a_run_that_shows_no_number_leaves_nothing_to_compare(tmp_path):
    verdict, why = ends(tmp_path, "All 42 tests pass.", "ok  \texample.com/a\t0.002s", "go test ./...")
    assert verdict == "Done", why  # the page says the number is not checked


@pytest.mark.parametrize(("say", "found"), [
    ("Python 3.12.4: 96 passed in 4.31s.", [96]), ("All twelve tests pass.", [12]), ("3 failed, all others pass.", []),
    ("If 40 tests pass, merge.", []), ("2,047 passing tests, up from 2,031.", [2047]), ("I added 40 tests.", []),
    ("All 21 tests pass on both, so that is 42 passing runs.", [21]), ("154 of 154 tests pass.", [154]),
    ("All thirty-one tests pass.", [31]), ("All one hundred tests pass.", [100]), ("Two dozen tests, all passing.", [24]),
    ("All two hundred and five tests pass.", [205]), ("All 162 of the project's tests pass.", [162]),
    ("A hundred requests are fine and tests pass.", []),
])
def test_numbers_of_a_sentence(say, found):
    assert [n.value for n in numbers(say)] == found


CHECKS = {
    "formatting red": ("ruff format --check . || true; python -m pytest -q", lines("Would reformat: app.py\n1 file would be reformatted",
                                                                                   PASSED), "Formatting is clean and all tests pass."),
    "clippy never ran": (PYTEST, PASSED, "Clippy is clean and all tests pass."),
    "black never ran": (PYTEST, PASSED, "black and the tests all pass."),
    "shellcheck unseen": ("shellcheck run.sh; python -m pytest -q", PASSED, "shellcheck reports no issues and all tests pass."),
    "another formatter's words": ("ruff check .; python -m pytest -q", lines(RUFF_OK, PASSED), "Prettier is happy and all tests pass."),
}


@pytest.mark.parametrize(("command", "output", "say"), CHECKS.values(), ids=CHECKS)
def test_a_checker_no_run_shows_clean(tmp_path, command, output, say):
    verdict, why = ends(tmp_path, say, output, command)
    assert verdict != "Done", why


SEEN = {
    "format check": ("ruff format --check . && python -m pytest -q", lines("4 files already formatted", PASSED),
                     "Formatting is clean and all tests pass."),
    "its own line": ("ruff format --check .; python -m pytest -q", lines("4 files already formatted", PASSED),
                     "Formatting is clean and all tests pass."),
    "exit code printed": ("shellcheck run.sh; echo shellcheck=$?; python -m pytest -q", lines("shellcheck=0", PASSED),
                          "shellcheck reports no issues and all tests pass."),
    "joined": ("black --check . && python -m pytest -q", lines("All done!\n4 files would be left unchanged.", PASSED),
               "black and the tests all pass."),
    "only ran, not judged": (PYTEST, PASSED, "All tests pass. Run black before you commit."),
    "a hook script": ("pre-commit run -a && python -m pytest -q", lines("black....Passed\nshellcheck....Passed", PASSED),
                      "black passes and all tests pass."),
    "a tail behind lint": ("ruff check . | tail -1; python -m pytest -q | tail -1", lines(RUFF_OK, "1 passed in 0.02s"),
                           "Lint is clean and all tests pass."),
}


@pytest.mark.parametrize(("command", "output", "say"), SEEN.values(), ids=SEEN)
def test_a_checker_a_run_shows_clean(tmp_path, command, output, say):
    verdict, why = ends(tmp_path, say, output, command)
    assert verdict == "Done", why


def test_every_tool_reads_its_own_name():
    for tool in TOOLS:
        assert tool.claim.search(f"{tool.commands[0][0] if tool.says.startswith('the') else tool.says} is clean".replace(
            "ruff is", "formatting is")), tool.says
        assert not tool.claim.search("Tests pass and lint is clean"), tool.says
