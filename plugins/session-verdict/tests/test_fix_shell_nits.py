"""SV-FIX-SHELL nits N1 to N4: a function name used as an argument, make and npm forms, runner lists."""
import json

import pytest
from shell_check import PASS, PYTEST, check, levels
from test_cli import isolated  # noqa: F401 - an autouse fixture

from session_verdict import shell
from session_verdict.wrappers import inner_steps

# ----------------------------------------------------------------------------------------------------------- N1


@pytest.mark.parametrize("command, names", [
    ("echo f && python3 -m pytest -q", {"echo", "python3"}),
    ("f && pytest", {"f", "pytest"}),
    ("pytest; f", {"pytest", "f"}),
    ("if f; then pytest; fi", {"f", "pytest"}),
    ("time f", {"f"}),
    ("bash -c 'f; pytest'", {"bash", "f", "pytest"}),
    ("eval f", {"eval", "f"}),
    ("xargs f < list", {"xargs", "f"}),
    ("echo $(f)", {"echo", "f"}),
    ("{ f; } | cat", {"f", "cat"}),
])
def test_used_words_are_the_words_run_as_commands(command, names):
    assert names <= shell.used_words(command)


def test_a_name_used_only_as_an_argument_is_not_a_used_word():
    for text in ("echo f && python3 -m pytest -q", "python3 -m pytest -q f", "cat f", "grep -n f app.py"):
        assert "f" not in shell.used_words(text), text


def test_a_line_that_cannot_be_read_in_full_gives_every_word():
    assert "f" in shell.used_words("$X f")
    assert "f" in shell.used_words("( " * 2_000 + "echo f" + " )" * 2_000)


def flow(second):
    return [("bash", "f() { :; }", "", 0), ("bash", second, PASS, 0)]


def test_a_function_name_that_is_only_an_argument_does_not_make_the_run_unproven(tmp_path, monkeypatch):
    control = check(tmp_path / "a", monkeypatch, [("bash", PYTEST, PASS, 0)])
    named = check(tmp_path / "b", monkeypatch, flow("echo f && python3 -m pytest -q"))
    assert named["verdict"] == control["verdict"] and levels(named) == levels(control)


@pytest.mark.parametrize("second", ["f && python3 -m pytest -q", "python3 -m pytest -q; f", "f; python3 -m pytest -q"])
def test_a_function_called_on_the_line_still_makes_the_run_unproven(tmp_path, monkeypatch, second):
    control = check(tmp_path / "a", monkeypatch, [("bash", PYTEST, PASS, 0)])
    called = check(tmp_path / "b", monkeypatch, flow(second))
    assert levels(called) != levels(control) or called["verdict"] != control["verdict"]
    assert "shell function" in json.dumps(called)


# ----------------------------------------------------------------------------------------------------------- N2


MAKEFILE = "test:\n\tpytest -q\n\nfast: ; pytest -q tests\nboth: dep ; ruff check\n\t@pytest -x\n"
PACKAGE = {"scripts": {"test": "pytest -q; eslint . && FOO=1 jest", "t2": "jest || echo no && echo also; lint",
                       "t3": "a && b", "t4": "echo 'a && b'"}}


@pytest.fixture
def project(tmp_path):
    (tmp_path / "Makefile").write_text(MAKEFILE)
    (tmp_path / "package.json").write_text(json.dumps(PACKAGE))
    return tmp_path


@pytest.mark.parametrize("argv", [("make", "test"), ("make", "-j", "4", "test"), ("make", "-j4", "test"),
                                  ("make", "-l", "2.5", "-k", "test"), ("make", "--jobs", "4", "test")])
def test_make_options_with_values_do_not_become_the_target(project, argv):
    assert inner_steps(project, argv) == ((("pytest", "-q"),), "Makefile")


@pytest.mark.parametrize("argv", [("make", "-sC", "sub", "test"), ("make", "-kf", "other.mk", "test"),
                                  ("make", "-C", "sub", "test"), ("make", "-f", "x", "test")])
def test_make_with_a_directory_or_file_option_is_not_read(project, argv):
    assert inner_steps(project, argv) is None


def test_an_inline_recipe_is_read(project):
    assert inner_steps(project, ("make", "fast")) == ((("pytest", "-q", "tests"),), "Makefile")
    assert inner_steps(project, ("make", "both")) == ((("ruff", "check"), ("pytest", "-x")), "Makefile")


def test_an_npm_script_is_split_on_semicolons_and_and_and_the_or_branch_is_no_step(project):
    assert inner_steps(project, ("npm", "test")) == ((("pytest", "-q"), ("eslint", "."), ("jest",)), "package.json")
    assert inner_steps(project, ("npm", "run", "t2")) == ((("jest",), ("lint",)), "package.json")
    assert inner_steps(project, ("npm", "run", "t3")) == ((("a",), ("b",)), "package.json")
    assert inner_steps(project, ("npm", "run", "t4")) == ((("echo", "a && b"),), "package.json")


def test_make_test_with_a_tab_recipe_and_npm_test_with_two_steps_give_what_they_gave(tmp_path):
    (tmp_path / "Makefile").write_text("test:\n\t@pytest -q\n\tpython3 -m pytest -x\n")
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "a && b"}}))
    steps = (("pytest", "-q"), ("python3", "-m", "pytest", "-x"))
    assert inner_steps(tmp_path, ("make", "test")) == (steps, "Makefile")
    assert inner_steps(tmp_path, ("npm", "test")) == ((("a",), ("b",)), "package.json")


# ----------------------------------------------------------------------------------------------------------- N3


@pytest.mark.parametrize("argv", [("cargo", "nextest", "run"), ("cargo", "nextest", "run", "--workspace"),
                                  ("deno", "test"), ("deno", "test", "--allow-read")])
def test_the_runner_table_knows_nextest_and_deno(argv):
    assert shell.runner_topic(argv) == "test"


@pytest.mark.parametrize("argv", [("cargo", "nextest", "list"), ("deno", "run", "x.ts"), ("deno", "fmt"),
                                  ("sudo", "-u", "other", "pytest"), ("uv", "run", "--with", "x", "pytest"),
                                  ("uv", "pip", "install", "pytest")])
def test_a_launcher_option_that_changes_the_user_or_the_environment_is_still_no_run(argv):
    assert shell.runner_topic(argv) is None
