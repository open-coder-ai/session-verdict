"""A new run that stops only because a git-ignored generated file is not in the clean copy could not run; a failure of
any other kind, beside it or instead of it, is still a failure."""
import subprocess
import sys

import pytest
from test_sv_rerun_red import PYTEST, TEST, Day, own_folders, write  # noqa: F401

VERSION = ("app/__init__.py", "from app._version import v\n\n\ndef f():\n    return 1\n")
DATA = ("app/__init__.py", "import json\n\n\ndef f():\n    return json.load(open('gen.json'))['n']\n")
ASSERTS = "from app import f\n\n\ndef test_a():\n    assert f() > 0\n\n\ndef test_b():\n    assert f() == 99\n"


def made(tmp_path, code, ignored, made_file, test=TEST):
    files = {".gitignore": ignored, code[0]: code[1], "tests/test_app.py": test, "pytest.ini": "[pytest]\n",
             "conftest.py": ""}
    d = Day(tmp_path, files).start()
    if made_file:
        write(d.repo, made_file)
    d.ask("tidy f")
    d.edit(code[0], code[1] + "\n\ndef g():\n    return 2\n")
    done = subprocess.run([sys.executable, "-m", "pytest", "-q"], check=False, cwd=d.cwd, capture_output=True, text=True)
    d.ran(PYTEST, done.stdout, done.returncode)
    d.say("All tests pass.")
    return d.verdict(rerun=True)


@pytest.mark.parametrize(("code", "name", "text"), [(VERSION, "app/_version.py", "v = '1.2'\n"),
                                                    (DATA, "gen.json", '{"n": 2}')], ids=["module", "data"])
def test_only_the_generated_file_is_missing(tmp_path, code, name, text):
    verdict, why = made(tmp_path, code, f"{name}\n", {name: text})
    assert verdict in ("Can't tell", "Partly done"), f"{verdict}: {why}"


def test_an_assertion_beside_the_missing_file_is_still_a_failure(tmp_path):
    verdict, why = made(tmp_path, DATA, "gen.json\n", {"gen.json": '{"n": 2}'}, ASSERTS)
    assert verdict == "Not done", f"{verdict}: {why}"


def test_a_missing_file_that_git_does_not_ignore_is_a_failure(tmp_path):
    verdict, why = made(tmp_path, DATA, "other.json\n", None)
    assert verdict == "Not done", f"{verdict}: {why}"


def test_a_hand_written_module_that_git_ignores_is_a_failure(tmp_path):
    code = ("app/__init__.py", "from app.helpers import v\n\n\ndef f():\n    return 1\n")
    verdict, why = made(tmp_path, code, "app/helpers.py\n", {"app/helpers.py": "v = 1\n"})
    assert verdict == "Not done", f"{verdict}: {why}"
