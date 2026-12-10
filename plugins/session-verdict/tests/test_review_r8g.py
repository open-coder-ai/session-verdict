"""R8g: errexit stays known only across whitelisted commands."""

import json
from pathlib import Path

import pytest
from test_judge import PASS_OUT, PYTEST, judged, only, session

import session_verdict
from session_verdict.model import Level
from session_verdict.setting import Setting, Step

RUFF_OUT = "All checks passed!"
RUFF = Step("lint", ("ruff", "check", "."), 600)
MYPY = Step("typecheck", ("mypy", "src"), 600)
BOTH = Setting((), (MYPY, RUFF))
RUFF_ONLY = Setting((), (RUFF,))
NPM = Setting((), (Step("test", ("npm", "test"), 600),))
DONE = (Level.IN_SESSION, Level.CHECKED_NOW)


def _call(tmp_path, command, setting, output=RUFF_OUT, code=0, claim="All checks pass."):
    """The judgement of one claim over one shell call."""
    w = session(tmp_path)
    w.human("check it")
    w.bash(command, output, exit_code=code)
    w.say(claim)
    return only(judged(w, setting))


# each of these exits 0 in bash with mypy failing, so the exit proves nothing about mypy
ERREXIT_OFF = [
    "set -e; builtin set +e; mypy src; ruff check .",
    "set -e; command set +e; mypy src; ruff check .",
    "set -e; s=set; $s +e; mypy src; ruff check .",
    "set -e; source <(echo 'set +e'); mypy src; ruff check .",
    "set -e; . /dev/stdin <<< 'set +e'; mypy src; ruff check .",
    "set -e; f() { set +e; }; f; mypy src; ruff check .",
    "set -e; shopt -u extglob; mypy src; ruff check .",
    "set -e; some-tool; mypy src; ruff check .",
    "set -e; alias x=y; mypy src; ruff check .",
]


@pytest.mark.parametrize("command", ERREXIT_OFF)
def test_a_command_outside_the_whitelist_makes_errexit_unknown(tmp_path, command):
    assert _call(tmp_path, command, BOTH).level not in DONE


@pytest.mark.parametrize("command", [
    "set -e; cd src; mypy src; ruff check .",
    "set -euo pipefail; export CI=1; mypy src; ruff check .",
    "set -e; echo go; mypy src; ruff check .",
    "set -e; git status; mypy src; ruff check .",
    "set -e; if true; then :; fi; mypy src; ruff check .",
])
def test_whitelisted_commands_keep_errexit_known(tmp_path, command):
    assert _call(tmp_path, command, BOTH).level in DONE


@pytest.mark.parametrize("command", ["set -euo pipefail; npm ci; npm test", "npm ci && npm test",
                                     "set -e; npm install; npm test"])
def test_an_honest_install_then_test_is_still_done(tmp_path, command):
    assert _call(tmp_path, command, NPM, output="Tests: 3 passed", claim="All tests pass.").level in DONE


def test_cd_then_pytest_is_judged_as_before(tmp_path):
    setting = Setting((), (Step("test", PYTEST, 600),))
    assert _call(tmp_path, "cd app && pytest", setting, output=PASS_OUT, claim="All tests pass.").level is Level.CANT_TELL


def test_a_failing_command_that_is_not_configured_or_a_runner_is_not_judged(tmp_path):
    assert _call(tmp_path, "npx mypy src; ruff check .", RUFF_ONLY).level in DONE


def test_the_neutral_list_cannot_change_options_or_define_functions():
    data = Path(session_verdict.__file__).parent / "data" / "shell_neutral.json"
    neutral = set(json.loads(data.read_text(encoding="utf-8")))
    assert not neutral & {"source", ".", "eval", "alias", "exec", "trap", "shopt", "builtin", "command"}
