"""A new run that stops only because a git-ignored generated file is not in the clean copy could not run; a failure of
any other kind, beside it or instead of it, is still a failure."""
import subprocess
import sys

import pytest
from gitfix import make_repo
from test_sv_rerun_red import PYTEST, TEST, Day, own_folders, run, write  # noqa: F401

from session_verdict import rerun, rerun_env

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


def clean_copy(tmp_path):
    """What pytest prints in a clean copy of the day's project, to say what a new run saw."""
    run(tmp_path, "clone", "-q", str(tmp_path / "repo"), str(tmp_path / "copy"))
    done = subprocess.run([sys.executable, "-m", "pytest", "-q"], check=False, cwd=tmp_path / "copy", capture_output=True, text=True)
    return f"exit {done.returncode}\nstdout: {done.stdout[-1500:]}\nstderr: {done.stderr[-3000:]}"


@pytest.mark.parametrize(("code", "name", "text"), [(VERSION, "app/_version.py", "v = '1.2'\n"),
                                                    (DATA, "gen.json", '{"n": 2}')], ids=["module", "data"])
def test_only_the_generated_file_is_missing(tmp_path, code, name, text):
    verdict, why = made(tmp_path, code, f"{name}\n", {name: text})
    assert verdict in ("Can't tell", "Partly done"), f"{verdict}: {why}\n{clean_copy(tmp_path)}"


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


CRASH = ("\nno tests ran in 0.08s\nTraceback (most recent call last):\n  File \"/x/_pytest/main.py\", line 333, in wrap_session\n"
         "    session.exitstatus = doit(config, session) or 0\n  File \"/x/app/__init__.py\", line 1, in <module>\n"
         "    from {0} import v\nModuleNotFoundError: No module named '{0}'\n")


def crashed(tmp_path, module, code=1):
    """What a pytest that crashed while it reported an import error is read as, in a project that holds `app`."""
    (tmp_path / "app").mkdir()
    raw = rerun.RawRun(code, None, False, CRASH.format(module))
    return rerun.classify(raw, is_setup=False, setup_configured=False, tree=tmp_path)[0]


def test_a_pytest_that_crashed_on_the_repo_s_own_module_failed(tmp_path):
    """Python 3.15: pytest 9.2 ends in a bare traceback where it printed an `E` line before."""
    assert crashed(tmp_path, "app.helpers") == "failed"


@pytest.mark.parametrize(("module", "code"), [("requests", 1), ("app.helpers", 5)], ids=["not installed", "nothing to collect"])
def test_a_crash_on_anything_else_could_not_run(tmp_path, module, code):
    assert crashed(tmp_path, module, code) == "could_not_run"


def test_a_crash_on_a_generated_file_names_it(tmp_path):
    top, tree = tmp_path / "top", tmp_path / "tree"
    make_repo(top, {".gitignore": "app/_version.py\n", "app/__init__.py": "\n"}, when="2026-12-01T09:00:00Z")
    write(top, {"app/_version.py": "v = 1\n"})
    (tree / "app").mkdir(parents=True)
    assert "`app/_version.py`" in (rerun_env.missing_made_file(top, tree, CRASH.format("app._version"), None) or "")
    assert rerun_env.missing_made_file(top, tree, CRASH.format("app.helpers"), None) is None
    summary, crash = CRASH.format("app._version").strip().split("\n", 1)
    assert "`app/_version.py`" in (rerun_env.missing_made_file(top, tree, f"{crash}\n\n{summary}\n", None) or "")
