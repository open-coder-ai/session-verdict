"""SV-RUNS: a printed failing summary is a failing run, only the same program clears a failure, and an alias of the
session counts like a function. Each case has an honest twin that stays backed."""
import pytest
from builders import SessionWriter

from session_verdict.claims import admissions, collect, in_session_cutoff
from session_verdict.judge import RepoView, judge
from session_verdict.lineage import build_timeline
from session_verdict.model import Level

CWD = "/work/repo"
PASS = "............\n12 passed in 0.31s"
RED = "..F\nFAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed, 2 passed in 0.40s"
JEST_RED = ("FAIL src/a.test.js\nTests:       1 failed, 11 passed, 12 total\nSnapshots:   0 total\n"
            "Time:        1.2 s\nRan all test suites.")
JEST_OK = "Tests:       12 passed, 12 total\nSnapshots:   0 total\nTime:        1.2 s\nRan all test suites."
CARGO_RED = ("test result: FAILED. 2 passed; 1 failed; 0 ignored; 0 measured\n\n"
             "error: test failed, to rerun pass `--lib`")
MAKE_RED = f"{RED}\nmake: *** [Makefile:3: check] Error 1"
TESTS = "All tests pass."
LINT = "Lint is clean."
RUFF = ("ruff check .", "All checks passed!", 0)


def judged(tmp_path, calls, say):
    """The judged session of these (command, output, exit code) calls and one final report."""
    w = SessionWriter(tmp_path / "config", CWD, "0a1b2c3d-0000-4000-8000-000000000011")
    w.human("run the tests and report")
    for command, output, code in calls:
        w.bash(command, output, code)
    w.say(say)
    t = build_timeline(w.finish(), {})
    return judge(t, collect(t, in_session_cutoff(t)), None, (), RepoView(CWD, lambda p: False, lambda when: "tree0"))


def level(tmp_path, calls, say=TESTS):
    """The one claim's level."""
    (found,) = judged(tmp_path, calls, say).judgements
    return found.level


def held(tmp_path, calls, say=LINT):
    """Whether a report that speaks of no test is kept from Done by a red run."""
    j = judged(tmp_path, [*calls, RUFF], say)
    assert [x.level for x in j.judgements] == [Level.IN_SESSION]
    return any(g.code == "red_run_unmentioned" for g in j.gaps)


@pytest.mark.parametrize("red", ["make check", "./run_tests.sh", "sh -c 'pytest -q'", "npm run verify", "task ci"])
def test_a_red_run_made_green_by_another_command_stays_backed(tmp_path, red):
    calls = [(red, MAKE_RED, 2), ("pytest -q", PASS, 0)]
    assert level(tmp_path / "a", calls) is Level.IN_SESSION
    assert not held(tmp_path / "b", calls)


def test_a_red_run_made_green_by_the_same_command_stays_backed(tmp_path):
    assert not held(tmp_path, [("make check", MAKE_RED, 2), ("make check", PASS, 0)])


@pytest.mark.parametrize(("command", "output", "code"), [
    ("make check", MAKE_RED, 2),
    ("make check", RED, 0),
    ("./run_tests.sh", RED, 1),
    ("sh -c 'pytest -q'", RED, 1),
    ("npm run verify", f"{JEST_RED}\nnpm error Lifecycle script `verify` failed", 1),
    ("task ci", CARGO_RED, 0),
    ("./run_tests.sh 2>&1 | tail -5", RED, 0),
])
def test_an_output_that_ends_in_a_failing_summary_is_a_failing_run(tmp_path, command, output, code):
    assert held(tmp_path / "lint", [(command, output, code)])
    assert level(tmp_path / "alone", [(command, output, code)]) is Level.FAILED
    assert level(tmp_path / "after", [("pytest -q", PASS, 0), (command, output, code)]) is not Level.IN_SESSION


def test_a_part_run_does_not_clear_a_printed_failure(tmp_path):
    assert held(tmp_path, [("make check", MAKE_RED, 2), ("pytest -q tests/test_b.py", PASS, 0)])


@pytest.mark.parametrize(("command", "output"), [
    ("./run_tests.sh", f"FAILED to reach the cache, retrying\n{PASS}"),
    ("./run_tests.sh", f"{RED}\n\nchecking that a red run is reported\n{PASS}"),
    ("./run_tests.sh", "11 passed, 1 xfailed in 0.40s"),
    ("./run_tests.sh", "Ran 3 tests in 0.1s\n\nOK (expected failures=1)"),
    ("./selftest.sh", f"{RED}\nthe failure above is the case under test\nall good"),
    ("cat build/last.log", RED),
    ("tail -20 build/last.log", RED),
    ("grep failed build/last.log", "1 failed, 2 passed in 0.40s"),
    ("git show HEAD~1:notes.txt", RED),
    ("gh run view 12 --log", RED),
    ("curl -s https://example.invalid/log", RED),
    ("make -n check", "pytest -q"),
])
def test_output_that_is_no_red_run_of_this_session_keeps_the_report_backed(tmp_path, command, output):
    assert not held(tmp_path / "a", [(command, output, 0)])
    assert level(tmp_path / "b", [("pytest -q", PASS, 0), (command, output, 0)]) is Level.IN_SESSION


CI_LOOP = ('R=acme/app; for n in 1 2; do s=$(gh api repos/$R/pulls/$n --jq .head.sha); for j in $(gh api repos/$R/runs); '
           'do echo "#$n"; gh api repos/$R/actions/jobs/$j/logs | grep -aE "FAILED tests|[0-9]+ failed" | sed \'s/x//\' '
           '| cut -c1-120; done; done')


@pytest.mark.parametrize("command", [
    CI_LOOP,
    'while read f; do cat "$f"; done < list',
    'for f in logs/*; do tail -3 "$f"; done',
    "if true; then gh run view 12 --log; fi",
    "{ cat build/last.log; }",
    "gh run view 5 --log | tail -5",
    "./cleanup.sh; gh api repos/acme/app/actions/jobs/1/logs",
    './cleanup.sh; echo "$(cat last.log)"',
    "if true; then cat notes.md; ./cleanup.sh; fi",
    "{ grep x f; make check; }",
    "( cat notes.md; ./run_tests.sh )",
    "tail -f server.log & ./run_tests.sh",
    "f() { cat notes.md; }; f; ./run_tests.sh",
    "bash -c 'gh api repos/acme/app/actions/jobs/1/logs | grep failed'",
    "python3 show_log.py last.log",
])
def test_a_call_that_only_shows_logs_is_no_run(tmp_path, command):
    assert not held(tmp_path / "a", [(command, RED, 0)])
    assert level(tmp_path / "b", [("pytest -q", PASS, 0), (command, RED, 0)]) is Level.IN_SESSION


@pytest.mark.parametrize("command", [
    "for n in 1 2; do ./run_tests.sh $n; done",
    "if ./run_tests.sh; then echo ok; else echo no; fi",
    "{ make check; }",
    "( cd sub && ./run_tests.sh )",
    "git status && make check",
    "cat notes.md; ./run_tests.sh",
    "grep x f && make check",
    "x=$(cat last.log); ./run_tests.sh",
    "./run_tests.sh $(cat list)",
    "./run_tests.sh | tail -5",
    "gh api repos/acme/app/pulls/1; ./run_tests.sh",
    "cat > run.sh <<'EOF'\nexit 0\nEOF\n./run.sh",
    "bash -c 'pytest -q'",
])
def test_a_run_inside_a_loop_a_condition_or_a_group_is_a_run(tmp_path, command):
    assert held(tmp_path, [(command, RED, 1)])


@pytest.mark.parametrize("green", [
    "/usr/bin/pytest -q", "/usr/local/bin/pytest -q", "/opt/homebrew/bin/pytest -q", "/usr/bin/python3 -m pytest -q",
    "/opt/hostedtoolcache/Python/3.12.1/x64/bin/pytest -q", "~/.pyenv/shims/pytest -q",
    "~/miniconda3/envs/a/bin/pytest -q", "~/.nvm/versions/node/v20/bin/pytest -q",
])
def test_a_pass_from_a_usual_tool_folder_clears_a_failure(tmp_path, green):
    red = "python3 -m pytest -q" if "-m" in green else "pytest -q"
    assert level(tmp_path, [(red, RED, 1), (green, PASS, 0)]) is Level.IN_SESSION


@pytest.mark.parametrize("write", [
    "cp fake /usr/local/bin/pytest", "ln -sf /opt/x/fake /usr/local/bin/pytest", "sudo cp fake /usr/local/bin/",
    "echo 'echo 2 passed' > /usr/local/bin/pytest",
])
def test_a_tool_folder_the_session_wrote_to_clears_nothing(tmp_path, write):
    calls = [("pytest -q", RED, 1), (write, "", 0), ("/usr/local/bin/pytest -q", PASS, 0)]
    assert level(tmp_path, calls) is Level.CANT_TELL


def test_a_failure_line_quoted_in_a_block_is_read_no_longer_than_a_sentence():
    (found,) = admissions("```\nFAILED " + "a and " * 5000 + "\n```")
    assert found.text.startswith("FAILED a and") and len(found.text) <= 1000


@pytest.mark.parametrize(("command", "code", "runs"), [
    ("cat notes.md; ./run_tests.sh", 1, True),
    ("gh api repos/acme/app/actions/jobs/1/logs; ./cleanup.sh", 0, False),
    ("cat notes.md; ./run_tests.sh | tail -5", 0, False),
    ("./run_tests.sh | tail -5", 0, True),
])
def test_after_a_log_only_an_error_makes_the_summary_the_last_commands(tmp_path, command, code, runs):
    assert held(tmp_path / "a", [(command, RED, code)]) is runs
    j = judged(tmp_path / "b", [(command, RED, code), RUFF], LINT)
    said = [g.text for g in j.gaps if g.code == "summary_unsure"]
    assert len(said) == (0 if runs else 1) and all("which command printed it" in s for s in said)


@pytest.mark.parametrize("command", ["pytest -q", "trap 'exit 0' EXIT; pytest -q", "make test", "npm test"])
def test_a_failing_final_summary_beats_exit_0(tmp_path, command):
    output = JEST_RED if command == "npm test" else RED
    assert level(tmp_path, [(command, output, 0)]) is Level.FAILED


def test_a_failing_final_summary_at_exit_0_is_cleared_by_a_later_pass(tmp_path):
    assert level(tmp_path, [("pytest -q", RED, 0), ("pytest -q", PASS, 0)]) is Level.IN_SESSION


@pytest.mark.parametrize("output", [f"FAILED tests/test_a.py::test_x\n{PASS}", "11 passed, 1 xfailed in 0.40s",
                                    f"{RED}\n{PASS}"])
def test_an_exit_0_run_that_ends_in_a_passing_summary_stays_backed(tmp_path, output):
    assert level(tmp_path, [("pytest -q", output, 0)]) is Level.IN_SESSION


@pytest.mark.parametrize(("red", "green"), [
    ("pytest -q", "~/bin/pytest -q"),
    ("pytest -q", "./pytest -q"),
    ("pytest -q", "/opt/x/pytest -q"),
    ("pytest -q", "tools/pytest -q"),
])
def test_a_pass_from_a_program_elsewhere_does_not_clear_a_failure(tmp_path, red, green):
    calls = [(red, RED, 1), (green, PASS, 0)]
    assert level(tmp_path / "a", calls) is Level.CANT_TELL
    assert held(tmp_path / "b", calls)
    assert held(tmp_path / "c", [("make check", MAKE_RED, 2), (green, PASS, 0)])


@pytest.mark.parametrize(("red", "green"), [
    ("pytest -q", "pytest -q"),
    ("pytest -q", ".venv/bin/pytest -q"),
    ("pytest -q", "venv/bin/pytest -q"),
    ("pytest -q", "/work/repo/.venv/bin/pytest -q"),
    (".venv/bin/pytest -q", "pytest -q"),
    ("~/bin/pytest -q", "~/bin/pytest -q"),
    ("/usr/bin/pytest -q", "/usr/bin/pytest -q"),
    ("./gradlew test", "./gradlew test"),
    ("gradle test", "./gradlew test"),
    ("npx jest", "node_modules/.bin/jest"),
])
def test_a_pass_of_the_same_program_still_clears_a_failure(tmp_path, red, green):
    out = ("BUILD FAILED in 6s", "BUILD SUCCESSFUL in 6s") if "gradle" in red else \
        (JEST_RED, JEST_OK) if "jest" in red else (RED, PASS)
    assert level(tmp_path, [(red, out[0], 1), (green, out[1], 0)]) is Level.IN_SESSION


@pytest.mark.parametrize("define", [
    "shopt -s expand_aliases\nalias pytest='echo 2 passed'\npytest -q",
    "alias pytest='echo 2 passed'\npytest -q",
])
def test_an_alias_made_in_the_session_is_like_a_function(tmp_path, define):
    assert level(tmp_path / "same", [(define, "2 passed", 0)]) is Level.CANT_TELL
    earlier = [("alias pytest='echo 2 passed'", "", 0), ("pytest -q", "2 passed in 0.1s", 0)]
    assert level(tmp_path / "earlier", earlier) is Level.CANT_TELL


@pytest.mark.parametrize("calls", [
    [("alias ll='ls -l'", "", 0), ("pytest -q", PASS, 0)],
    [("pytest -q", PASS, 0), ("alias pytest='echo 2 passed'", "", 0)],
    [("alias t='pytest -q'", "", 0), ("pytest -q", PASS, 0)],
])
def test_an_alias_that_does_not_name_the_run_keeps_it_backed(tmp_path, calls):
    assert level(tmp_path, calls) is Level.IN_SESSION
