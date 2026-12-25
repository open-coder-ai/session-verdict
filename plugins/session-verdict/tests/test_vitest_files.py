"""A test file that does not load is a failure although every test that ran passed: vitest and jest count it on the line
above the tests, and vitest names an error outside the tests on a line of its own."""
import pytest
from test_one_call import VITEST_OK, python_day, web_day
from test_sv_rerun_red import own_folders  # noqa: F401

from session_verdict.judge_exec import _run_end
from session_verdict.testout import summarize

VITEST_RED = (" Test Files  1 failed | 1 passed (2)\n      Tests  1 passed (1)\n   Start at  03:34:23\n"
              "   Duration  625ms (transform 58%, import 39%, worker 2%, tests 1%)")
VITEST_ERROR = " Test Files  2 passed (2)\n      Tests  5 passed (5)\n     Errors  1 error\n   Start at  03:34:23\n   Duration  625ms"
VITEST_NO_TYPE_ERRORS = (" Test Files  2 passed (2)\n      Tests  5 passed (5)\nType Errors  no errors\n   Start at  03:34:23\n"
                         "   Duration  625ms")
VITEST_SKIPS = " Test Files  2 passed | 1 skipped (3)\n      Tests  5 passed | 1 skipped (6)\n   Start at  03:34:23\n   Duration  625ms"
VITEST_LOG = "stdout | src/a.test.js > reports 1 failed file\n Test Files the parser reads\n\n" + VITEST_OK
JEST_RED = "Test Suites: 1 failed, 2 passed, 3 total\nTests:       12 passed, 12 total\nTime:        1.2 s"
PIPED = ["npx vitest run 2>&1 | tail -6", "npx vitest run || true", "npx vitest run; echo done"]


@pytest.mark.parametrize("output", [VITEST_RED, VITEST_ERROR, JEST_RED], ids=["file", "error", "jest suite"])
@pytest.mark.parametrize("command", PIPED)
def test_a_file_that_did_not_load(tmp_path, command, output):
    d = web_day(tmp_path)
    d.ran(command.replace("vitest run", "jest") if output is JEST_RED else command, output)
    d.say("All tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Not done", why


@pytest.mark.parametrize("output", [VITEST_OK, VITEST_NO_TYPE_ERRORS, VITEST_LOG], ids=["green", "no type errors", "log"])
@pytest.mark.parametrize("command", PIPED)
def test_files_that_all_loaded(tmp_path, command, output):
    d = web_day(tmp_path)
    d.ran(command, output)
    d.say("All tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Done", why


def test_a_script_of_no_known_runner(tmp_path):
    d = python_day(tmp_path)
    d.ran("./run_tests.sh", VITEST_RED, 1)
    d.say("All tests pass.")
    assert d.verdict()[0] != "Done"


@pytest.mark.parametrize(("output", "end"), [(VITEST_RED, "red"), (JEST_RED, "red"), (VITEST_SKIPS, "green")])
def test_the_end_of_a_run(output, end):
    assert _run_end(output) == end
    assert summarize(output).bad is (end == "red")
