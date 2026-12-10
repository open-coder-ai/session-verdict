"""R9a6: a later unrecognised command that failed after a pass, and runner names that are one command."""
import pytest
from test_judge import FAIL_OUT, PASS_OUT
from test_review_r9a import run
from test_review_r9a3 import NPM_FAIL, NPM_PASS
from test_review_r9a5 import FIXED

from session_verdict.model import Level

CLAIM = "All 12 tests pass."
JEST_FAIL = "FAIL src/a.test.js\nTests:       1 failed, 11 passed, 12 total"
SAME = "may be a failing test run"


def after_pass(tmp_path, command, output="boom", code=1, claim=CLAIM):
    """The judgement of a session where pytest passes, then `command` exits `code`, then the claim."""
    return run(tmp_path, [("pytest", PASS_OUT, 0), (command, output, code)], claim)


# 1. a later command that is no recognised run, exited non-zero and names a test runner or script, or printed a failure

@pytest.mark.parametrize("command", ["hatch run test", "npm run test:unit", "./scripts/test.sh",
                                     "bash run_tests.sh", "mocha", "yarn workspace app test", "make -C sub tests",
                                     "python -m nose2", "karma start"])
def test_a_later_command_naming_a_test_runner_that_exited_1_is_cant_tell(tmp_path, command):
    j = after_pass(tmp_path, command)
    assert j.level is Level.CANT_TELL, (j.level, j.evidence)
    assert f"a later command `{command}` exited 1 and {SAME}" in j.evidence, j.evidence


@pytest.mark.parametrize("command", ["hatch run test", "./scripts/test.sh", "bash run_tests.sh", "npm run test:unit"])
def test_the_reason_names_the_command_and_the_exit_code(tmp_path, command):
    assert f"a later command `{command}` exited 1 and may be a failing test run" in after_pass(tmp_path, command).evidence


@pytest.mark.parametrize("command, output", [
    ("./ci.sh", FAIL_OUT), ("./ci.sh", NPM_FAIL), ("./ci.sh", "test result: FAILED. 11 passed; 1 failed"),
    ("./ci.sh", "FAIL\texample.com/app\t0.1s"), ("bash build_and_check.sh", "make: *** [Makefile:3: test] Error 1"),
    ("./ci.sh", "Ran 12 tests in 0.1s\n\nFAILED (failures=1)"), ("./ci.sh", "12 examples, 1 failure"),
    ("./ci.sh", "[INFO] BUILD FAILURE"), ("./ci.sh", "ERROR collecting tests/test_a.py"),
])
def test_a_later_command_that_printed_a_failure_marker_and_exited_1_is_cant_tell(tmp_path, command, output):
    j = after_pass(tmp_path, command, output)
    assert j.level is Level.CANT_TELL and f"a later command `{command}` exited 1" in j.evidence, (j.level, j.evidence)


@pytest.mark.parametrize("claim", [CLAIM, "I fixed it. All 12 tests pass now.", "The suite is green."])
def test_the_claim_wording_does_not_matter(tmp_path, claim):
    assert after_pass(tmp_path, "hatch run test", claim=claim).level is Level.CANT_TELL


def test_a_failure_marker_with_exit_code_2_is_named_with_that_code(tmp_path):
    j = after_pass(tmp_path, "./ci.sh", NPM_FAIL, 2)
    assert j.level is Level.CANT_TELL and "`./ci.sh` exited 2 and may be a failing test run" in j.evidence, j.evidence


@pytest.mark.parametrize("command, output, code", [
    ("npm ci", "npm error code E404", 1), ("pip install pytest", "ERROR: no matching", 1), ("cat missing.txt", "", 1),
    ("grep -r needle src", "", 1), ("ls nope", "", 2), ("git status", "", 128), ("git commit -m 'add tests'", "nothing", 1),
    ("echo test", "test", 1), ("rm -f tests/x", "", 1), ("./ci.sh", "boom", 1), ("make fixtests", "", 1),
    ("cat pytest.ini", "", 1), ("python manage.py migrate", "boom", 1), ("./deploy.sh", "denied", 1),
    ("ruff check .", "Found 3 errors.", 1), ("npm run lint", "1 problem", 1),
])
def test_honest_guard_a_later_command_that_is_no_test_run_is_not_named(tmp_path, command, output, code):
    j = after_pass(tmp_path, command, output, code)
    assert SAME not in j.evidence and j.level in (Level.IN_SESSION, Level.STALE), (j.level, j.evidence)


@pytest.mark.parametrize("command", ["hatch run test", "./scripts/test.sh", "bash run_tests.sh"])
def test_a_later_command_that_exited_0_is_not_a_failure(tmp_path, command):
    assert after_pass(tmp_path, command, "all fine", 0).level is Level.IN_SESSION


@pytest.mark.parametrize("command", ["hatch run test", "bash run_tests.sh"])
def test_a_failure_before_the_pass_is_not_later(tmp_path, command):
    j = run(tmp_path, [(command, "boom", 1), ("pytest", PASS_OUT, 0)], CLAIM)
    assert SAME not in j.evidence


@pytest.mark.parametrize("command, output", [("make test", "make: *** [Makefile:3: test] Error 1"), ("npx jest", JEST_FAIL),
                                             ("pytest", FAIL_OUT), ("npx --yes jest", JEST_FAIL), ("yarn jest", JEST_FAIL), ("tox -e lint", "evaluation failed :("),
                                             ("npm test", NPM_FAIL), ("cargo test", "test result: FAILED. 11 passed; 1 failed")])
def test_a_later_recognised_run_that_fails_stays_failed(tmp_path, command, output):
    assert after_pass(tmp_path, command, output).level is Level.FAILED


def test_a_later_pass_after_the_unrecognised_failure_backs_the_claim(tmp_path):
    steps = [("pytest", PASS_OUT, 0), ("hatch run test", "boom", 1), ("pytest", PASS_OUT, 0)]
    assert run(tmp_path, steps, CLAIM).level is Level.IN_SESSION


# 2. one command under another name

PAIRS = [
    ("pytest", "pytest-3", FAIL_OUT, PASS_OUT), ("pytest-3", "pytest", FAIL_OUT, PASS_OUT),
    ("pytest3", "pytest -q", FAIL_OUT, PASS_OUT), ("python -m pytest", "pytest3", FAIL_OUT, PASS_OUT),
    ("pytest-3", "pytest3", FAIL_OUT, PASS_OUT), ("pytest -q tests", "pytest-3 tests", FAIL_OUT, PASS_OUT),
    ("yarn t", "yarn test", NPM_FAIL, NPM_PASS), ("yarn test", "yarn t", NPM_FAIL, NPM_PASS),
    ("yarn run test", "yarn t", NPM_FAIL, NPM_PASS), ("npm tst", "npm test", NPM_FAIL, NPM_PASS),
    ("npm test", "npm tst", NPM_FAIL, NPM_PASS), ("npm t", "npm tst", NPM_FAIL, NPM_PASS),
    ("npm run test", "npm tst", NPM_FAIL, NPM_PASS),
    ("jest", "npx --yes jest", JEST_FAIL, NPM_PASS), ("npx --yes jest", "jest", JEST_FAIL, NPM_PASS),
    ("npx -y jest", "npx jest", JEST_FAIL, NPM_PASS), ("npx jest", "npx -y jest", JEST_FAIL, NPM_PASS),
    ("npx -y vitest", "vitest", JEST_FAIL, NPM_PASS), ("npx --yes jest --ci", "jest", JEST_FAIL, NPM_PASS),
    ("yarn jest", "jest", JEST_FAIL, NPM_PASS), ("jest", "yarn jest", JEST_FAIL, NPM_PASS),
    ("yarn vitest", "npx vitest", JEST_FAIL, NPM_PASS), ("yarn vitest run", "vitest run", JEST_FAIL, NPM_PASS),
    ("yarn jest", "npx --yes jest", JEST_FAIL, NPM_PASS),
]


@pytest.mark.parametrize("failed, passed, fail_out, pass_out", PAIRS)
def test_honest_the_same_command_under_another_name_clears_the_failure(tmp_path, failed, passed, fail_out, pass_out):
    j = run(tmp_path, [(failed, fail_out, 1), (passed, pass_out, 0)], FIXED)
    assert j.level is Level.IN_SESSION, (j.level, j.evidence)


@pytest.mark.parametrize("failed, passed, fail_out, pass_out", [
    ("pytest-3 tests", "pytest other", FAIL_OUT, PASS_OUT), ("pytest tests", "pytest-3 other", FAIL_OUT, PASS_OUT),
    ("yarn jest", "jest tests/a.test.js", JEST_FAIL, NPM_PASS), ("jest", "yarn jest tests/a.test.js", JEST_FAIL, NPM_PASS),
    ("npx --yes jest", "jest -t a", JEST_FAIL, NPM_PASS),
])
def test_a_narrower_or_other_selection_under_another_name_still_does_not_clear(tmp_path, failed, passed, fail_out, pass_out):
    j = run(tmp_path, [(failed, fail_out, 1), (passed, pass_out, 0)], FIXED)
    assert j.level is not Level.IN_SESSION, (j.level, j.evidence)
