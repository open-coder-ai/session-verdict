"""The launcher the re-run starts `python -m pytest` and `python -m unittest` through, as
`python -I launch.py <runner> <fd> ...`.

`python -m <runner>` puts the working directory (the judged repo) first on sys.path before the runner is imported, so a
repo file named `pytest.py`, `unittest.py`, `pluggy.py` or `_pytest/` would run in place of the runner. Here the runner
is imported first, with -I (no working directory, no user site, no PYTHON* variables); only then does the working
directory join sys.path, so the tests still import the repo's own modules as `python -m` lets them.

The launcher also writes one JSON line per test result to the inherited descriptor <fd> as each result happens (`-` for
none). That record is append-only for the code under test, so a result the runner reported cannot be taken back.

This file runs under the step's own Python, which may differ from the checker's: it imports nothing from
session_verdict and uses only the standard library.
"""
import contextlib
import importlib
import json
import os
import re
import sys


def _put(fd, **line):
    """Write one record line to the descriptor; a closed or full descriptor never changes the run."""
    if fd is None:
        return
    try:
        os.write(fd, (json.dumps(line) + "\n").encode("utf-8", errors="replace"))
    except OSError:
        pass


def _import_all(names):
    """Import each name now, so a repo file of that name cannot be found later; a name that is not installed, or fails
    to import, is skipped: the runner copes with that as it always did."""
    for name in names:
        with contextlib.suppress(Exception):
            importlib.import_module(name)


def _preload_pytest():
    """Import pytest, every module of its own `_pytest` package and its dependencies' top-level modules. Submodules of
    an imported package are looked up in that package's own folder, so only top-level names need to be in place."""
    import pkgutil

    importlib.import_module("pytest")  # first: a missing pytest must read "No module named 'pytest'"
    import _pytest

    for info in pkgutil.walk_packages(_pytest.__path__, "_pytest."):
        _import_all([info.name])
    with contextlib.suppress(Exception):  # without the metadata the named modules below still go in
        from importlib import metadata

        for requirement in metadata.requires("pytest") or ():
            if "extra ==" in requirement:
                continue
            name = re.match(r"[A-Za-z0-9_.-]+", requirement).group(0)
            tops = (metadata.distribution(name).read_text("top_level.txt") or "").split()
            _import_all(tops or [name.replace("-", "_")])
    _import_all(["pluggy", "iniconfig", "packaging", "exceptiongroup", "tomli", "colorama"])


def _pytest(fd, args):
    """Run pytest with a plugin that records every report as it happens."""
    _preload_pytest()
    import pytest

    class Record:
        # The repo's folder joins sys.path only after pytest has loaded its plugins from the installed packages' entry
        # points: a repo-local `*.dist-info` or `*.egg-info` with a [pytest11] entry would otherwise load a plugin of the
        # repo's own. Conftest files and the tests are imported after this, as `python -m pytest` lets them.
        @pytest.hookimpl(tryfirst=True)
        def pytest_load_initial_conftests(self, early_config, parser, args):
            sys.path.insert(0, os.getcwd())

        def pytest_runtest_logreport(self, report):
            if report.when == "call" or report.outcome != "passed":
                _put(fd, k="t", id=report.nodeid, w=report.when, o=report.outcome)

        def pytest_collectreport(self, report):
            if report.failed:
                _put(fd, k="t", id=report.nodeid, w="collect", o="failed")

        def pytest_sessionfinish(self, session, exitstatus):
            _put(fd, k="end", s=int(exitstatus))

    sys.argv[:] = ["pytest", *args]
    raise SystemExit(int(pytest.main(list(args), plugins=[Record()])))


def _unittest(fd, args):
    """Run unittest the way `python -m unittest` does, with a result class that records every outcome."""
    _import_all(["unittest", "unittest.main", "unittest.loader", "unittest.runner", "unittest.result", "unittest.suite",
                 "unittest.case", "unittest.signals", "unittest.util", "argparse", "fnmatch", "traceback", "warnings",
                 "pprint", "difflib", "collections", "re", "functools", "contextlib", "time", "io", "signal", "types"])
    import unittest

    class Result(unittest.TextTestResult):
        def addSuccess(self, test):
            super().addSuccess(test)
            _put(fd, k="t", id=test.id(), o="passed")

        def addFailure(self, test, err):
            super().addFailure(test, err)
            _put(fd, k="t", id=test.id(), o="failed")

        def addError(self, test, err):
            super().addError(test, err)
            _put(fd, k="t", id=test.id(), o="failed")

        def addSkip(self, test, reason):
            super().addSkip(test, reason)
            _put(fd, k="t", id=test.id(), o="skipped")

        def addExpectedFailure(self, test, err):
            super().addExpectedFailure(test, err)
            _put(fd, k="t", id=test.id(), o="passed")

        def addUnexpectedSuccess(self, test):
            super().addUnexpectedSuccess(test)
            _put(fd, k="t", id=test.id(), o="failed")

        def addSubTest(self, test, subtest, err):
            super().addSubTest(test, subtest, err)
            if err is not None:
                _put(fd, k="t", id=subtest.id(), o="failed")

    class Runner(unittest.TextTestRunner):
        resultclass = Result

    sys.path.insert(0, os.getcwd())
    sys.argv[:] = ["python -m unittest", *args]
    code = 0
    try:
        unittest.main(module=None, testRunner=Runner)
    except SystemExit as exc:
        code = exc.code
    code = code if isinstance(code, int) else (0 if code is None else 1)
    _put(fd, k="end", s=int(code))
    raise SystemExit(code)


def main(argv):
    """`<runner> <fd or -> <runner arguments...>`."""
    runner, fd = argv[0], (None if argv[1] == "-" else int(argv[1]))
    hook = os.environ.get("SV_DEPS_HOOK")
    if hook:  # -I ignores PYTHONPATH, so the installed environment's hook is run from here (deps_hook.py)
        import runpy

        with contextlib.suppress(Exception):
            runpy.run_path(hook, run_name="sv_deps_hook")
    {"pytest": _pytest, "unittest": _unittest}[runner](fd, argv[2:])


if __name__ == "__main__":
    main(sys.argv[1:])
