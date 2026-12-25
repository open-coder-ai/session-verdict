"""Several checkers in one call: each command is judged by what it printed itself, never by its neighbour's summary."""
import pytest
from test_sv_rerun_red import FAILED, FIXED, PASSED, PROJECT, SVC, Day, own_folders  # noqa: F401

from session_verdict.judge_call import _FAMILIES, _families, _results

BOTH = pytest.mark.parametrize("rerun", [False, True], ids=["plain", "rerun"])
ALL = "All tests pass."
RUFF_RED = ("F401 [*] `os` imported but unused\n --> app.py:1:8\n  |\n1 | import os\n  |        ^^\n  |\n"
            "help: Remove unused import: `os`\n\nFound 1 error.\n[*] 1 fixable with the `--fix` option.")
RUFF_OK = "All checks passed!"
GO_RED = "--- FAIL: TestF (0.00s)\n    f_test.go:7: bad\nFAIL\nFAIL\texample.com/svc\t0.002s\nFAIL"
GO_OK = "ok  \texample.com/svc\t0.002s"
VITEST_OK = " Test Files  3 passed (3)\n      Tests  5 passed (5)\n   Start at  10:00:00\n   Duration  1.20s"
VITEST_RED = (" Test Files  1 failed | 2 passed (3)\n      Tests  1 failed | 4 passed (5)\n   Start at  10:00:00\n"
              "   Duration  1.20s")
JEST_OK = "Test Suites: 3 passed, 3 total\nTests:       12 passed, 12 total\nTime:        1.2 s"
TSC_RED = "src/a.ts(1,1): error TS2322: Type 'string' is not assignable to type 'number'."
ESLINT_RED = "/w/src/a.js\n  1:1  error  'x' is not defined  no-undef\n\n✖ 3 problems (3 errors, 0 warnings)"
ESLINT_WARNS = "/w/src/a.js\n  1:1  warning  Unexpected console statement  no-console\n\n✖ 1 problem (0 errors, 1 warning)"
MYPY_OK = "Success: no issues found in 4 source files"
MYPY_RED = "app.py:1: error: Incompatible types  [assignment]\nFound 1 error in 1 file (checked 4 source files)"
WEB = {"package.json": '{"scripts": {"test": "vitest run", "lint": "eslint ."}}\n', "src/a.js": "export const f = () => 1\n"}


def python_day(tmp_path, files=PROJECT):
    d = Day(tmp_path, files).start()
    d.ask("make f return 2")
    d.edit("app.py", FIXED)
    return d


def web_day(tmp_path):
    d = Day(tmp_path, WEB).start()
    d.ask("make f return 2")
    d.edit("src/a.js", "export const f = () => 2\n")
    return d


def lines(*parts):
    return "\n".join(parts)


RED = {
    "lint; tests": ("ruff check .; python -m pytest -q", lines(RUFF_RED, PASSED), 0, "Lint is clean and all tests pass."),
    "lint and tests on lines": ("ruff check .\npython -m pytest -q", lines(RUFF_RED, PASSED), 0, "Lint is clean and all tests pass."),
    "tests; lint": ("python -m pytest -q; ruff check .", lines(FAILED, RUFF_OK), 0, "Lint is clean and all tests pass."),
    "go; pytest": ("(cd svc && go test ./...); python -m pytest -q", lines(GO_RED, PASSED), 0, ALL),
    "pytest; go": ("python -m pytest -q; (cd svc && go test ./...)", lines(FAILED, GO_OK), 0, ALL),
    "two pythons": ("python3.10 -m pytest -q; python3.12 -m pytest -q", lines(FAILED, PASSED), 0, ALL),
    "two folders": ("python -m pytest -q tests/a; python -m pytest -q tests/b", lines(FAILED, PASSED), 0, ALL),
    "a loop": ("for d in a b; do (cd $d; python -m pytest -q); done", lines(FAILED, PASSED), 0, ALL),
    "types; tests": ("mypy .; python -m pytest -q", lines(MYPY_RED, PASSED), 0, "The type check passes and all tests pass."),
    "types and tests through true": ("mypy . || true; python -m pytest -q", lines(MYPY_RED, PASSED), 0,
                                     "The type check passes and all tests pass."),
}


@BOTH
@pytest.mark.parametrize(("command", "output", "code", "say"), RED.values(), ids=RED)
def test_a_red_check_is_not_backed_by_its_neighbour(tmp_path, command, output, code, say, rerun):
    d = python_day(tmp_path, SVC)
    d.ran(command, output, code)
    d.say(say)
    verdict, why = d.verdict(rerun)
    # a new run that ran the failed pytest again and passed answers it; it says nothing of any other checker
    assert (verdict == "Done") is (rerun and output.startswith(FAILED) and "python3.10" not in command
                                   and "for d" not in command), why


@pytest.mark.parametrize(("command", "output", "say"), [
    ("npx tsc --noEmit\nnpx eslint .\nnpx vitest run", lines(TSC_RED, ESLINT_RED, VITEST_OK),
     "All tests pass, the type check passes and lint is clean."),
    ("npx tsc --noEmit; npx vitest run", lines(TSC_RED, VITEST_OK), "The type check passes and all tests pass."),
    ("npx eslint .; npx vitest run", lines(ESLINT_RED, VITEST_OK), "Lint is clean and all tests pass."),
    ("npx vitest run; npx eslint .", lines(VITEST_RED, ESLINT_WARNS), "Lint is clean and all tests pass."),
])
def test_a_red_check_in_a_web_project(tmp_path, command, output, say):
    d = web_day(tmp_path)
    d.ran(command, output)
    d.say(say)
    assert d.verdict()[0] == "Not done"


GREEN = {
    "lint; tests": ("ruff check .; python -m pytest -q", lines(RUFF_OK, PASSED), 0, "Lint is clean and all tests pass."),
    "lint and tests on lines": ("ruff check .\npython -m pytest -q", lines(RUFF_OK, PASSED), 0, "Lint is clean and all tests pass."),
    "tests; lint": ("python -m pytest -q; ruff check .", lines(PASSED, RUFF_OK), 0, "Lint is clean and all tests pass."),
    "a repairing lint; tests": ("ruff check --fix .; python -m pytest -q",
                                lines("Found 2 errors (2 fixed, 0 remaining).", PASSED), 0, "Lint is clean and all tests pass."),
    "types; lint; tests": ("mypy .; ruff check .; python -m pytest -q", lines(MYPY_OK, RUFF_OK, PASSED), 0,
                           "The type check passes, lint is clean and all tests pass."),
    "go; pytest": ("(cd svc && go test ./...); python -m pytest -q", lines(GO_OK, PASSED), 0, ALL),
    "whole, then a folder again": ("python -m pytest -q; python -m pytest -q", lines(PASSED, PASSED), 0, ALL),
    "joined with &&": ("ruff check . && python -m pytest -q", lines(RUFF_OK, PASSED), 0, "Lint is clean and all tests pass."),
    "exit codes echoed": ("ruff check .; echo lint=$?; python -m pytest -q; echo tests=$?",
                          lines(RUFF_OK, "lint=0", PASSED, "tests=0"), 0, "Lint is clean and all tests pass."),
    "piped to tail": ("ruff check .; python -m pytest -q 2>&1 | tail -5", lines(RUFF_OK, PASSED), 0,
                      "Lint is clean and all tests pass."),
}


@BOTH
@pytest.mark.parametrize(("command", "output", "code", "say"), GREEN.values(), ids=GREEN)
def test_several_green_checks_in_one_call(tmp_path, command, output, code, say, rerun):
    d = python_day(tmp_path, SVC)
    d.ran(command, output, code)
    d.say(say)
    verdict, why = d.verdict(rerun)
    assert verdict == "Done", why


def test_green_tests_then_a_green_folder_are_no_failure(tmp_path):
    d = python_day(tmp_path, SVC)
    d.ran("python -m pytest -q; (cd svc && go test ./...)", lines(PASSED, GO_OK))
    d.say(ALL)
    verdict, why = d.verdict()
    assert verdict in ("Done", "Can't tell"), why


@pytest.mark.parametrize(("command", "output", "say"), [
    ("npx eslint .; npx vitest run", lines(ESLINT_WARNS, VITEST_OK), "Lint is clean and all tests pass."),
    ("npx jest; npx vitest run", lines(JEST_OK, VITEST_OK), ALL),
    ("npx vitest run; npx eslint .", VITEST_OK, "Lint is clean and all tests pass."),
])
def test_several_green_checks_in_a_web_project(tmp_path, command, output, say):
    d = web_day(tmp_path)
    d.ran(command, output)
    d.say(say)
    verdict, why = d.verdict()
    assert verdict == "Done", why


def test_a_check_that_printed_nothing_is_not_seen(tmp_path):
    """`tsc` says nothing when it passes, and its exit code is not kept: the green tests after it do not speak for it."""
    d = web_day(tmp_path)
    d.ran("npx tsc --noEmit; npx vitest run", VITEST_OK)
    d.say("The type check passes and all tests pass.")
    verdict, why = d.verdict()
    assert verdict not in ("Done", "Not done"), why


ECHOED = {
    "silent and green": ("npx tsc --noEmit; echo \"tsc=$?\"; npx vitest run", "tsc=0", "Done"),
    "silent and red": ("npx tsc --noEmit > types.txt; echo \"tsc=$?\"; npx vitest run", "tsc=2", "Not done"),
    "bare number": ("npx tsc --noEmit; echo $?; npx vitest run", "0", "Done"),
    "joined": ("npx tsc --noEmit && npx eslint .; echo exit $?; npx vitest run", "exit 0", "Done"),
}
UNSURE = {
    "not printed": ("npx tsc --noEmit; echo \"tsc=$?\"; npx vitest run", ""),
    "printed twice": ("npx tsc --noEmit; echo \"tsc=$?\"; npx vitest run", "tsc=0\ntsc=0"),
    "of a pipe": ("npx tsc --noEmit | tail -5; echo \"tsc=$?\"; npx vitest run", "tsc=0"),
    "of another command": ("npx tsc --noEmit; date; echo \"tsc=$?\"; npx vitest run", "tsc=0"),
}


def types_and_tests(tmp_path, command, printed):
    d = web_day(tmp_path)
    d.ran(command, lines(printed, VITEST_OK))
    d.say("The type check passes and all tests pass.")
    return d.verdict()


@pytest.mark.parametrize(("command", "printed", "wanted"), ECHOED.values(), ids=ECHOED)
def test_an_exit_code_the_call_prints(tmp_path, command, printed, wanted):
    verdict, why = types_and_tests(tmp_path, command, printed)
    assert verdict == wanted, why


@pytest.mark.parametrize(("command", "printed"), UNSURE.values(), ids=UNSURE)
def test_an_exit_code_that_is_not_the_check_s(tmp_path, command, printed):
    assert types_and_tests(tmp_path, command, printed)[0] not in ("Done", "Not done")


def test_a_make_goal_that_failed_before_a_green_one(tmp_path):
    d = python_day(tmp_path)
    d.ran("make lint; make test", lines("ruff check .", RUFF_RED, "make: *** [Makefile:8: lint] Error 1", "pytest -q", PASSED))
    d.say("`make lint` and `make test` both succeed.")
    verdict, why = d.verdict()
    assert verdict == "Not done", why


def test_a_red_lint_after_green_tests_leaves_the_tests_green(tmp_path):
    d = python_day(tmp_path)
    d.ran("python -m pytest -q; ruff check .", lines(PASSED, RUFF_RED), 1)
    d.say("All tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Done", why


def test_green_lint_before_red_tests_is_not_called_red(tmp_path):
    d = python_day(tmp_path)
    d.ran("ruff check .; python -m pytest -q", lines(RUFF_OK, FAILED), 1)
    d.edit("app.py", "def f():\n    return 4\n")
    d.ran("python -m pytest -q")
    d.say("All tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Done", why


@pytest.mark.parametrize(("argv", "topic", "output", "bad"), [
    (("cargo", "test"), "test", "test result: ok. 3 passed; 0 failed\ntest result: FAILED. 1 passed; 1 failed", [True]),
    (("python", "-m", "unittest"), "test", "Ran 3 tests in 0.1s\n\nOK (skipped=1)", [False]),
    (("npx", "vitest", "run"), "test", VITEST_OK + "\n" + VITEST_RED, [False, True]),
    (("npm", "test"), "test", JEST_OK + "\n" + PASSED, [False, False]),
    (("pyright",), "typecheck", "0 errors, 1 warning, 0 informations", [False]),
    (("flake8",), "lint", "a.py:1:1: F401 'os' imported but unused\nb.py:2:3: E225 missing whitespace", [True]),
    (("pytest",), "test", "no tests ran in 0.01s", [None]),
    (("pytest",), "test", "2 skipped in 0.01s", [None]),
])
def test_results_read_from_an_output(argv, topic, output, bad):
    assert [s.bad for s in _results(output, _families(argv, topic))] == bad


def test_every_family_has_a_failing_line():
    assert all(f.bad.pattern and (f.commands or f.id == "bundler") for f in _FAMILIES)


@pytest.mark.parametrize("command", ["go test ./... && ruff check .", "ruff check .; go test ./..."])
def test_a_run_of_no_test_beside_another_check(tmp_path, command):
    """`go` prints no result line when no package has a test; a neighbour's green line does not stand in for it."""
    none = "?   \texample.com/svc\t[no test files]"
    d = python_day(tmp_path)
    d.ran(command, lines(none, RUFF_OK) if command.startswith("go") else lines(RUFF_OK, none))
    d.say(ALL)
    verdict, why = d.verdict()
    assert verdict != "Done", why
