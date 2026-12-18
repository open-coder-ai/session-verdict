"""An environment failure of a re-run is named as its own cause and never read as what the agent did (SV-RERUN-REAL)."""

import sys

import pytest
from gitfix import commit_all, make_repo, run, write

from session_verdict import rerun_env
from session_verdict.model import Verdict
from session_verdict.rerun import rerun_all
from session_verdict.setting import Setting, Step
from session_verdict.verdict import _environment_why

WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable


def diag(output, code=1, found=True, failures=None, env=(), argv=("npm", "test"), passed=None, local=None):
    return rerun_env.diagnose(argv, output, code, found, failures, env, passed, local)


def test_missing_program_is_named():
    assert diag("", 127, found=False) == "could not re-run: `npm` not found in the environment, so the tests never ran"


def test_missing_dependency_is_named_but_a_real_failure_is_not_blamed_on_it():
    text = "> jest\nsh: 1: jest: not found\n"
    assert "`jest` not found: the repo's own dependencies are not installed" in diag(text, 127)
    assert diag(text, 127, failures=2) is None  # a test summary with failures: the work's own
    assert diag("FAIL x\n", 1) is None


def test_service_down_is_named_only_when_every_failure_has_the_cause():
    out = "E   ConnectionRefusedError: [Errno 111] Connection refused\n" * 2
    assert "local service" in diag(out, 1, failures=2)
    assert diag(out, 1, failures=3) is None  # one failure has no cause line: it may be the work's
    assert diag(out, 1) is None  # no count of failures: never the shortcut
    assert diag(out + "AssertionError: 1 != 2\n", 1, failures=2) is None


def test_a_stray_cause_line_beside_a_real_error_stays_a_failure():
    stray = "ECONNREFUSED retrying\nE   KeyError: 'x'\n1 failed, 5 passed\n"
    assert diag(stray, 1, failures=1) is None
    jest = "console.log ECONNREFUSED 127.0.0.1:5432\n  TypeError: x is not a function\nTests: 2 failed, 3 passed\n"
    assert diag(jest, 1, failures=2) is None
    assert diag("ECONNREFUSED retrying\n1 failed, 5 passed\n", 1, failures=1) is None  # a retry line is no cause


def test_missing_env_file_is_named_only_with_a_config_error_and_a_missing_file():
    out = "KeyError: 'DATABASE_URL'\n"
    got = diag(out, 1, failures=1, env=(".env",))
    assert "`.env`" in got and "not copied" in got and "DATABASE_URL" not in got
    assert diag(out, 1, failures=1) is None  # no gitignored settings file exists: leave it as a failure


def test_a_pass_and_an_unknown_failure_are_untouched():
    assert diag("ok\n", 0) is None
    assert diag("boom\n", 2) is None


def _repo(tmp_path, files):
    repo = tmp_path / "repo"
    make_repo(repo, files, when=WHEN)
    return repo


def _one(repo, code):
    results, _ = rerun_all(repo, Setting((), (Step("t", (PY, "-c", code), 30),)))
    return results[0]


def test_rerun_service_down_could_not_run_and_a_real_failure_failed(tmp_path):
    repo = _repo(tmp_path, {"a.txt": "x\n"})
    down = _one(repo, "import sys;print('ECONNREFUSED 127.0.0.1:5432');print('1 failed in 0.1s');sys.exit(1)")
    assert (down.outcome, down.environment) == ("could_not_run", True) and "local service" in down.reason
    real = _one(repo, "import sys;print('AssertionError: 1 != 2 ECONNREFUSED');print('1 failed in 0.1s');sys.exit(1)")
    assert (real.outcome, real.environment) == ("failed", False)
    ok = _one(repo, "pass")
    assert (ok.outcome, ok.environment) == ("pass", False)


def test_rerun_env_file_missing_is_named_and_not_copied(tmp_path):
    repo = _repo(tmp_path, {".gitignore": ".env\n", "a.txt": "x\n"})
    write(repo, {".env": "TOKEN=hunter2\n"})
    code = ("import os,sys;print(os.path.exists('.env'));print(\"KeyError: 'TOKEN'\");print('1 failed in 0.1s');sys.exit(1)")
    got = _one(repo, code)
    assert got.outcome == "could_not_run" and got.environment and "`.env`" in got.reason
    assert "hunter2" not in got.reason
    plain = _repo(tmp_path / "p", {"a.txt": "x\n"})
    assert _one(plain, code).outcome == "failed"  # no settings file to blame: the failure stays the work's


def test_unknown_tool_in_the_step_is_its_own_cause(tmp_path):
    repo = _repo(tmp_path, {"a.txt": "x\n"})
    results, _ = rerun_all(repo, Setting((), (Step("t", ("no-such-tool-xyz", "test"), 30),)))
    assert results[0].outcome == "could_not_run" and results[0].environment
    assert results[0].reason.startswith("could not re-run: `no-such-tool-xyz` not found")


def test_why_names_the_cause_and_never_touches_done():
    class R:
        environment, outcome = True, "could_not_run"
        reason = "could not re-run: `npm` not found in the environment, so the tests never ran"

    why = _environment_why(Verdict.CANT_TELL, "no final claim has a run in the record.", (R(),))
    assert why.endswith("Could not re-run: 'npm' not found in the environment.")
    assert _environment_why(Verdict.DONE, "ok.", (R(),)) == "ok."
    assert _environment_why(Verdict.PARTLY, "x.", ()) == "x."


pytest.importorskip("pytest")


def test_slow_suite_reruns_only_affected_tests_and_is_never_a_pass(tmp_path):
    repo = _repo(tmp_path, {"mod.py": "def f():\n    return 1\n", "test_slow.py": "import time\n\ndef test_slow():\n    time.sleep(60)\n"})
    base = run(repo, "rev-parse", "HEAD").strip()
    write(repo, {"mod.py": "def f():\n    return 2\n", "test_mod.py": "from mod import f\n\ndef test_f():\n    assert f() == 2\n"})
    commit_all(repo, "work", WHEN)
    step = Step("pytest", (PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"), 8)
    results, _ = rerun_all(repo, Setting((), (step,)), base)
    got = results[0]
    assert got.outcome == "could_not_run" and got.environment  # a pass of a part is not a pass of the suite
    assert "test_mod.py" in got.reason and "rest of the suite was not re-run" in got.reason


def test_slow_suite_affected_failure_is_a_failure(tmp_path):
    repo = _repo(tmp_path, {"mod.py": "def f():\n    return 1\n", "test_slow.py": "import time\n\ndef test_slow():\n    time.sleep(60)\n"})
    base = run(repo, "rev-parse", "HEAD").strip()
    write(repo, {"test_mod.py": "from mod import f\n\ndef test_f():\n    assert f() == 2\n"})
    commit_all(repo, "work", WHEN)
    step = Step("pytest", (PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"), 8)
    results, _ = rerun_all(repo, Setting((), (step,)), base)
    assert results[0].outcome == "failed" and "only the affected tests were re-run" in results[0].reason


def test_missing_package_with_no_test_run_is_the_environment_but_a_real_run_is_not():
    node = "Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'vite' imported from /x/vite.config.ts\n"
    assert "`vite` is not installed" in diag(node, 1, passed=None)
    py = "E   ModuleNotFoundError: No module named 'freezegun'\n"
    assert "`freezegun` is not installed" in diag(py, 2, failures=1, passed=None)
    assert diag(py, 1, failures=1, passed=5) is None  # tests did run: a failing import inside one is the work's
    local = "Error: Cannot find module './util'\n"
    assert diag(local, 1, passed=None) is None  # a relative path is the work's own file


def test_rerun_pytest_collection_missing_module_is_named(tmp_path):
    repo = _repo(tmp_path, {"test_a.py": "import nopkg_xyz\n\ndef test_a():\n    pass\n"})
    results, _ = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"), 60),)))
    got = results[0]
    assert got.outcome == "could_not_run" and got.environment and "`nopkg_xyz` is not installed" in got.reason, got.reason


def test_a_module_of_the_repo_itself_that_does_not_load_is_the_works():
    out = "E   ModuleNotFoundError: No module named 'app.helpers'\n"
    assert diag(out, 2, failures=1, passed=None, local=lambda n: n == "app") is None
    assert diag(out, 2, failures=1, passed=None, local=lambda n: False) is not None
