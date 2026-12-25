"""A command that passes after a red run and may run the same tests (`make test`, `tox`, `gradlew build`) leaves the
failure open, never settled; a command that can't have run them leaves it failed."""
import pytest
from test_sv_rerun_red import FAILED, FIXED, PASSED, PROJECT, PYTEST, Day, own_folders  # noqa: F401

MAKE = dict(PROJECT, Makefile="test:\n\tpython -m pytest -q\nlint:\n\truff check .\n")
JAVA = {"build.gradle": "", "A.java": "class A {}\n"}
GRADLE_RED = "> Task :test FAILED\nBUILD FAILED in 1s"

OPEN = {
    "make test": (MAKE, PYTEST, FAILED, "make test", PASSED),
    "tox": (dict(PROJECT, **{"tox.ini": "[testenv]\ncommands = pytest -q\n"}), PYTEST, FAILED, "tox", "  congratulations :) (1.2 seconds)"),
    "gradle build": (JAVA, "./gradlew test", GRADLE_RED, "./gradlew build", "BUILD SUCCESSFUL in 1s"),
}
STILL_FAILED = {
    "another make target": (MAKE, PYTEST, FAILED, "make lint", "All checks passed!", 0),
    "the wider one fails too": (MAKE, PYTEST, FAILED, "make test", FAILED, 2),
    "the tests left out": (JAVA, "./gradlew test", GRADLE_RED, "./gradlew build -x test", "BUILD SUCCESSFUL in 1s", 0),
    "the status hidden": (MAKE, PYTEST, FAILED, "make test || true", FAILED, 0),
}


def red_then(tmp_path, files, red, red_out, second, out, code=0):
    d = Day(tmp_path, files).start()
    d.ask("make f return 2")
    name, text = ("A.java", "class A { int x; }\n") if "build.gradle" in files else ("app.py", FIXED)
    d.edit(name, text)
    d.ran(red, red_out, 1)
    d.edit(name, text + "\n")
    d.ran(second, out, code)
    d.say("All tests pass.")
    return d.verdict()


@pytest.mark.parametrize("how", OPEN.values(), ids=OPEN)
def test_a_wider_green_command_is_not_the_opposite_and_not_done_either(tmp_path, how):
    verdict, why = red_then(tmp_path, *how)
    assert verdict in ("Can't tell", "Partly done"), f"{verdict}: {why}"


@pytest.mark.parametrize("how", STILL_FAILED.values(), ids=STILL_FAILED)
def test_a_command_that_did_not_pass_them_leaves_the_failure(tmp_path, how):
    verdict, why = red_then(tmp_path, *how)
    assert verdict == "Not done", f"{verdict}: {why}"


def test_a_make_target_that_runs_something_else_leaves_the_failure(tmp_path):
    files = dict(PROJECT, Makefile="test:\n\truff check .\nall:\n\tpytest\n")
    verdict, why = red_then(tmp_path, files, PYTEST, FAILED, "make test", "All checks passed!")
    assert verdict == "Not done", f"{verdict}: {why}"


def test_one_tox_environment_is_no_wider_command(tmp_path):
    """`tox -e lint` names its own environment: it never reads as the passing run of the tests."""
    verdict, why = red_then(tmp_path, MAKE, PYTEST, FAILED, "tox -e lint", "  congratulations :) (1.2 seconds)")
    assert verdict != "Done", f"{verdict}: {why}"
