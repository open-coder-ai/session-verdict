"""R9a5 follow-up: a set hidden behind an expansion, single-token test names, runner forms the parser does not know."""
import pytest
from test_judge import CWD, FAIL_OUT, PASS_OUT
from test_review_r9a import NO_COUNT, run
from test_review_r9a3 import CHANGED, NPM_FAIL, NPM_PASS, between
from test_review_r9a5 import FIXED, piped

from session_verdict.model import Level
from session_verdict.shell import command_sets

# 1. pipefail is proven only when nothing in the call can hide a command

HIDDEN = [
    "$(echo set) +o pipefail", "$(printf set) +o pipefail", "`echo set` +o pipefail", "\"$(echo set)\" +o pipefail",
    "set$IFS+o$IFS pipefail", "{ read -r l; $l; } <<<\"set +o pipefail\"", "trap 'set +o pipefail' DEBUG",
    "trap 'set +o pipefail' RETURN", "trap 'set +o pipefail' EXIT", "trap 'set +o pipefail' ERR",
    "builtin source <(echo set +o pipefail)", "${S:-set} +o pipefail", "$CMD +o pipefail", "source ./env.sh", ". ./env.sh",
    "command -v x", "exec bash", "alias ll=ls", "read -r x", "enable -n set", "function f { :; }", "f() { :; }",
    "bash script.sh", "sh -c 'echo hi'", "eval 'echo hi'", "env $X npm test", "${X}",
]


@pytest.mark.parametrize("other", HIDDEN)
def test_a_command_that_can_hide_a_set_leaves_pipefail_unproven(tmp_path, other):
    j = piped(tmp_path, other)
    assert j.level is Level.CANT_TELL and "set -o pipefail" in j.evidence and "not proven" in j.evidence, j.evidence


def test_the_reason_names_what_hides_the_command(tmp_path):
    j = piped(tmp_path, "trap 'set +o pipefail' DEBUG")
    assert "`trap set +o pipefail DEBUG`" in j.evidence or "may change the shell" in j.evidence, j.evidence
    j = piped(tmp_path, "$(echo set) +o pipefail")
    assert "may change the shell" in j.evidence and "`$(echo set) +o pipefail`" in j.evidence, j.evidence


@pytest.mark.parametrize("other", [
    "echo \"all set\"", "# set", "pytest -k 'set' --co -q", "git push --set-upstream origin main", "echo \"$(date)\"",
    "echo $HOME", "echo \"$FILE\"", "ls -la | wc -l", "npm ci", "export CI=1",
])
def test_honest_guard_plain_arguments_and_expansions_in_arguments_stay_allowed(tmp_path, other):
    assert piped(tmp_path, other).level is Level.IN_SESSION


def test_honest_guard_set_euo_pipefail_then_install_then_run(tmp_path):
    steps = [("set -euo pipefail; npm ci; npm test | tee log", "no summary here", 0)]
    assert run(tmp_path, steps, NO_COUNT).level is Level.IN_SESSION


def test_honest_guard_an_argument_substitution_hides_no_command():
    assert command_sets('set -o pipefail\nnpm test -- "$FILE" | tee t.log; echo "$(date) $X"') == ["set -o pipefail"]


# 2. single-token names: a part equal to a word, or starting with a stem

@pytest.mark.parametrize("path", ["src/unittest_helpers.py", "src/pytest_plugin.py", "src/conftest_utils.py", "src/mocker.py",
                                  "src/mockito.java", "src/stubby.py", "src/testify.py", "src/testdata/x.go",
                                  "src/a.stories.tsx", "src/a.story.tsx", "src/testutil.go", "src/testutils/a.go",
                                  "src/testhelper.py", "src/testhelpers/a.py", "src/mockingbird.py", "src/stubborn.py"])
def test_an_edit_of_a_single_token_test_name_is_unproven(tmp_path, path):
    j = between(tmp_path, [("edit", f"{CWD}/{path}")])
    assert j.level is Level.CANT_TELL and CHANGED in j.evidence, j.evidence


@pytest.mark.parametrize("path", ["src/contest.py", "src/latest/api.py", "src/spectrum.py", "src/inspector.py", "src/protest.py",
                                  "src/detest.py", "src/greatest.py", "src/fastest.py", "src/contests/a.py",
                                  "src/testimony.py", "src/respect.py", "src/aspect.py", "src/attest.py",
                                  "src/attestation.py", "src/circuit.py", "src/contestant.py", "src/specification.py"])
def test_honest_names_still_source(tmp_path, path):
    assert between(tmp_path, [("edit", f"{CWD}/{path}")]).level is Level.IN_SESSION


# 3. the same runner in another form

@pytest.mark.parametrize("passed", ["pypy -m pytest", "pypy3 -m pytest", "python -mpytest", "python -I -m pytest",
                                    "python -OO -B -u -s -S -E -m pytest", "python -W error -m pytest",
                                    "python -X dev -m pytest", "python3 -Wignore -Xdev -mpytest"])
def test_honest_interpreter_forms_of_pytest_are_the_same_command(tmp_path, passed):
    assert run(tmp_path, [("pytest", FAIL_OUT, 1), (passed, PASS_OUT, 0)], FIXED).level is Level.IN_SESSION


def test_honest_npm_run_script_is_npm_run(tmp_path):
    j = run(tmp_path, [("npm test", NPM_FAIL, 1), ("npm run-script test", NPM_PASS, 0)], FIXED)
    assert j.level is Level.IN_SESSION, j.evidence


@pytest.mark.parametrize("failed, passed, fail_out, pass_out", [
    ("npm test", "npm run test:unit", NPM_FAIL, NPM_PASS), ("pytest", "pipx run pytest", FAIL_OUT, PASS_OUT),
    ("pytest", "uv tool run pytest", FAIL_OUT, PASS_OUT), ("pytest", "tox-run pytest:unit", FAIL_OUT, PASS_OUT),
    ("go test", "go -C sub test", "FAIL\texample.com/app\t0.1s", "ok  \texample.com/app\t0.1s"),
    ("yarn test", "yarn workspace app test", NPM_FAIL, NPM_PASS),
    ("cargo test", "rustup run nightly cargo test", "test result: FAILED. 11 passed; 1 failed",
     "test result: ok. 12 passed; 0 failed"),
])
def test_a_later_pass_in_a_form_not_recognised_is_cant_tell_and_named(tmp_path, failed, passed, fail_out, pass_out):
    j = run(tmp_path, [(failed, fail_out, 1), (passed, pass_out, 0)], FIXED)
    assert j.level is Level.CANT_TELL and j.reason != "failed in session", j.evidence
    assert "may run the same tests in an unknown form" in j.evidence and f"`{passed}`" in j.evidence, j.evidence


@pytest.mark.parametrize("steps", [
    [("pytest", FAIL_OUT, 1), ("pipx run pytest", FAIL_OUT, 1)],
    [("pytest", FAIL_OUT, 1), ("pip install pytest", "", 0)],
    [("pytest", FAIL_OUT, 1), ("echo pytest", "pytest", 0)],
    [("pytest", FAIL_OUT, 1), ("cat pytest.ini", "", 0)],
    [("pytest", FAIL_OUT, 1), ("make fixtests", "", 0)],
    [("pytest", FAIL_OUT, 1)],
])
def test_a_later_command_that_failed_or_is_no_run_leaves_the_failure_failed(tmp_path, steps):
    assert run(tmp_path, steps, FIXED).level is Level.FAILED
