"""Runs one test in its own process, as `python -I probe.py <job.json>`, and writes what happened to a result file.

Imports nothing from session_verdict: it runs under the repository's Python. As in launch.py, the runner is imported
before the repository's folder joins sys.path.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import runpy
import shlex
import sys

_PYTHON = re.compile(r"(python|pypy)[\d.]*(\.exe)?$", re.IGNORECASE)
_ISOLATING = re.compile(r"-[a-zA-Z]*[IES]")
_NOT_DATA = (".py", ".pyc", "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini")


def _load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _unfollowed(executable, args, env) -> bool:
    """Whether a child process is a Python that will not note its lines: isolated, or without the variable."""
    if isinstance(args, (str, bytes)):  # Windows reports one command line, not a list
        try:
            words = [w.strip('"') for w in shlex.split(os.fsdecode(args), posix=False)]
        except ValueError:
            return False
    else:
        words = [os.fsdecode(a) for a in args]
    if not words or not _PYTHON.match(re.split(r"[\\/]", os.fsdecode(executable or words[0]))[-1]):
        return False
    flags = []
    for word in words[1:]:
        if not word.startswith("-") or word in ("-c", "-m"):
            break
        flags.append(word)
    return any(_ISOLATING.match(f) for f in flags) or (env is not None and "SVC_TRACE" not in env)


def _watch(tracer, tree: str, opened: set):
    """Audit hook: note repository files the test reads, and child Pythons whose lines cannot be seen."""
    root = os.path.normcase(os.path.realpath(tree)) + os.sep

    def hook(event, args):
        if event == "open" and not tracer.on:
            with contextlib.suppress(Exception):  # a data file read while the test module loads counts too
                path = os.path.normcase(os.path.abspath(args[0]))
                if path.startswith(root) and not path.endswith(_NOT_DATA) and "__pycache__" not in path:
                    opened.add(path[len(root):].replace(os.sep, "/"))
        if not tracer.on:
            return
        with contextlib.suppress(Exception):  # a watcher must never change the run
            if event == "open" and isinstance(args[0], str):
                path = os.path.normcase(os.path.abspath(args[0]))
                if path.startswith(root) and "__pycache__" not in path:
                    opened.add(path[len(root):].replace(os.sep, "/"))
            elif event in ("os.system", "os.posix_spawn"):
                tracer.mark("P")
            elif event == "subprocess.Popen":
                tracer.mark("P")
                if _unfollowed(args[0], args[1], args[3]):
                    tracer.mark("U")

    sys.addaudithook(hook)


def _in_code(tracer, trace) -> bool:
    """Whether the error was raised by the repository's code itself, not by a check in a test file."""
    last = False
    while trace is not None:
        name = trace.tb_frame.f_code.co_filename
        if tracer.rel(name) is not None:
            last = True
        elif os.path.normcase(os.path.realpath(name)).startswith(tracer.tree):
            last = False
        trace = trace.tb_next
    return last


def _pytest(job, tracer, result) -> bool:
    """Run the test under pytest; False when pytest is not installed."""
    launch = _load("sv_launch", job["launch"])
    try:
        launch._preload_pytest()
    except ModuleNotFoundError as exc:
        if exc.name == "pytest":
            return False
        raise
    import pytest

    class Plugin:
        @pytest.hookimpl(tryfirst=True)
        def pytest_load_initial_conftests(self, early_config, parser, args):
            sys.path.insert(0, os.getcwd())

        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_protocol(self, item, nextitem):
            tracer.phase = "s"
            tracer.start()
            yield
            tracer.stop()

        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_call(self, item):
            tracer.set_phase("c")
            yield
            tracer.set_phase("s")

        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_makereport(self, item, call):
            made = (yield).get_result()
            if made.failed and (call.excinfo is None or not _in_code(tracer, call.excinfo.value.__traceback__)):
                result["by_check"] = True

        def pytest_runtest_logreport(self, report):
            if report.failed:
                result["failed"] = True
            elif report.skipped and not hasattr(report, "wasxfail"):
                result["skipped"] += 1
            elif report.when == "call":
                result["passed"] += 1

        def pytest_collectreport(self, report):
            if report.failed:
                result["collect_error"] = True

    args = ["-q", "-p", "no:cacheprovider", job["nodeid"]]
    if importlib.util.find_spec("xdist") is not None:
        args = ["-n", "0", *args]
    sys.argv[:] = ["pytest", *args]
    result["exit"] = int(pytest.main(args, plugins=[Plugin()]))
    return True


def _unittest(job, tracer, result) -> None:
    """Run the test under unittest."""
    import unittest

    sys.path.insert(0, os.getcwd())
    suite = unittest.defaultTestLoader.loadTestsFromName(job["dotted"])
    if unittest.defaultTestLoader.errors:
        result["collect_error"] = result["failed"] = True
        return
    class Result(unittest.TextTestResult):
        def _see(self, err):
            if not _in_code(tracer, err[2]):
                result["by_check"] = True

        def addFailure(self, test, err):
            super().addFailure(test, err)
            self._see(err)

        def addError(self, test, err):
            super().addError(test, err)
            self._see(err)

        def addSubTest(self, test, subtest, err):
            super().addSubTest(test, subtest, err)
            if err is not None:
                self._see(err)

        def addUnexpectedSuccess(self, test):
            super().addUnexpectedSuccess(test)
            result["by_check"] = True

    tracer.start()
    done = unittest.TextTestRunner(stream=io.StringIO(), resultclass=Result).run(suite)
    tracer.stop()
    result["failed"] = not done.wasSuccessful()
    result["skipped"] = len(done.skipped)
    result["passed"] = done.testsRun - len(done.skipped) - len(done.failures) - len(done.errors)
    result["exit"] = 0 if done.wasSuccessful() else 1


def _modules(job, tracer, result) -> None:
    """The repository's modules that are loaded, and any module of it that came from outside the copy."""
    tree = os.path.normcase(os.path.realpath(job["tree"])) + os.sep
    real = os.path.normcase(os.path.realpath(job["real"])) + os.sep
    environment = job.get("environment")
    environment = os.path.normcase(os.path.realpath(environment)) + os.sep if environment else None
    own = set(job["own"])
    loaded, leaked, tests = [], [], []
    for name, module in list(sys.modules.items()):
        where = getattr(module, "__file__", None)
        if not isinstance(where, str) or not where:
            continue
        probe = os.path.normcase(os.path.realpath(where))
        if probe.startswith(tree):
            if (rel := tracer.rel(where)) is not None:
                loaded.append(rel)
            else:
                tests.append(name.rsplit(".", 1)[-1])
        elif environment and probe.startswith(environment) and name.partition(".")[0] not in own:
            continue
        elif probe.startswith(real) or name.partition(".")[0] in own:
            leaked.append(name)
    result["modules"], result["leaked"], result["test_modules"] = sorted(loaded), sorted(leaked)[:5], sorted(tests)


def main(argv: list[str]) -> None:
    """Run the job's one test and write the result file."""
    with open(argv[0], encoding="utf-8") as handle:
        job = json.load(handle)
    hook = os.environ.get("SV_DEPS_HOOK")
    if hook:
        with contextlib.suppress(Exception):
            runpy.run_path(hook, run_name="sv_deps_hook")
    trace = _load("sv_trace", job["tracer"])
    tracer = trace.Tracer(job["tree"], job["trace"])
    opened: set = set()
    _watch(tracer, job["tree"], opened)
    result = {"failed": False, "collect_error": False, "passed": 0, "skipped": 0, "exit": None, "runner": True,
              "by_check": False}
    if job["nodeid"] is None or not _pytest(job, tracer, result):
        if job["dotted"] is None:
            result["runner"] = False
        else:
            _unittest(job, tracer, result)
    tracer.stop()
    _modules(job, tracer, result)
    result["opened"] = sorted(opened)[:200]
    with open(job["result"], "w", encoding="utf-8") as handle:
        json.dump(result, handle)


if __name__ == "__main__":
    main(sys.argv[1:])
