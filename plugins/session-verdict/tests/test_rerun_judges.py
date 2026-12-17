"""F-SV-RERUN: the re-run judges what actually happened.

Each finding of the independent review (R-SV1 H4 to H8, M1, M3, M7, R-SV2 L3, R-SV3 H2, M2) has a test that fails on the
earlier code, and beside it the correct form that must still pass.
"""
import os
import signal
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, run, write

from session_verdict import detect, rerun
from session_verdict.rerun import RawRun, classify, rerun_all
from session_verdict.setting import Setting, Step
from session_verdict.testout import collection_cause, junit_counts, summarize

WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
PYTEST = ("python", "-m", "pytest", "-q")
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX behaviour")


def one(tmp_path, files, argv=(PY, "-m", "pytest", "-q"), base=None, name="pytest", setup=()):
    """Commit files in a new repo and re-run one command over it; return its row."""
    repo = tmp_path / "repo"
    make_repo(repo, files, when=WHEN)
    results, _ = rerun_all(repo, Setting(tuple(setup), (Step(name, tuple(argv), 120),)), base)
    return results[-1]


PASSING = {"app.py": "def f():\n    return 2\n", "tests/test_app.py": "from app import f\n\n\ndef test_f():\n    assert f() == 2\n"}


# -- H4: a collection error that is the code's own is a failure -----------------------------------------------------


@pytest.mark.parametrize("files", [
    {**PASSING, "app.py": "def f(:\n    return 2\n"},
    {**PASSING, "tests/test_app.py": "from app import f\n\n\ndef test_f(:\n    assert f() == 2\n"},
    {**PASSING, "app.py": "def g():\n    return 2\n"},
    {**PASSING, "app.py": "def f():\n\treturn 2\n        return 3\n"},
    {**PASSING, "app/__init__.py": "", "tests/test_app.py": "import app.missing_part\n\n\ndef test_f():\n    pass\n",
     "app.py": None},
], ids=["syntax-error", "syntax-error-in-test", "cannot-import-name", "tab-error", "missing-submodule-of-repo-package"])
def test_a_collection_error_in_the_repos_own_code_is_a_failure(tmp_path, files):
    row = one(tmp_path, {k: v for k, v in files.items() if v is not None})
    assert row.outcome == "failed" and "collection error" in row.reason


@pytest.mark.parametrize("files", [
    {**PASSING, "tests/test_app.py": "import a_package_nobody_installed_xyz\n\n\ndef test_f():\n    pass\n"},
    {"src/mypkg/__init__.py": "X = 1\n", "tests/test_x.py": "from mypkg import X\n\n\ndef test_x():\n    assert X\n"},
], ids=["missing-third-party", "src-layout-not-installed"])
def test_a_module_that_is_not_installed_stays_could_not_run(tmp_path, files):
    row = one(tmp_path, files)
    assert row.outcome == "could_not_run"


def test_a_passing_suite_is_still_a_pass(tmp_path):
    assert one(tmp_path, PASSING).outcome == "pass"


def test_collection_cause_reads_where_a_name_was_loaded_from(tmp_path):
    out = "E   ImportError: cannot import name 'x' from 'requests' (/usr/lib/python3/site-packages/requests/__init__.py)\n"
    assert collection_cause(out, str(tmp_path)) == "missing"
    here = f"E   ImportError: cannot import name 'x' from 'app' ({tmp_path}/app.py)\n"
    assert collection_cause(here, str(tmp_path)) == "code"
    assert collection_cause("E   SyntaxError: invalid syntax\n") == "code"
    assert collection_cause("ERROR tests/t.py - IndentationError: unexpected indent\n") == "code"
    assert collection_cause("E   ModuleNotFoundError: No module named 'zzz'\n") == "missing"
    assert collection_cause("E   ValueError: nope\n") == "unknown"


# -- H5: toolchains that resolve through HOME -----------------------------------------------------------------------


def test_toolchain_homes_are_passed_through_when_they_exist(tmp_path):
    home = tmp_path / "me"
    (home / ".rustup").mkdir(parents=True)
    env = rerun.toolchain_env({"HOME": str(home)})
    assert env == {"RUSTUP_HOME": str(home / ".rustup"), "RUSTUP_AUTO_INSTALL": "0"}
    assert rerun.toolchain_env({"HOME": str(tmp_path / "nobody")}) == {}
    mine = tmp_path / "elsewhere"
    mine.mkdir()
    assert rerun.toolchain_env({"HOME": str(home), "RUSTUP_HOME": str(mine)})["RUSTUP_HOME"] == str(mine)
    assert "RUSTUP_HOME" not in rerun.toolchain_env({"HOME": str(home), "RUSTUP_HOME": "relative"})


def test_the_step_sees_the_toolchain_home_and_still_a_home_of_its_own(tmp_path, monkeypatch):
    home = tmp_path / "me"
    (home / ".rustup").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("RUSTUP_HOME", raising=False)
    env = rerun._env(tmp_path)
    assert env["RUSTUP_HOME"] == str(home / ".rustup") and env["HOME"] == str(tmp_path / "home")


def test_a_toolchain_that_cannot_be_chosen_is_could_not_run_not_failed():
    out = "error: rustup could not choose a version of cargo to run, because one wasn't specified explicitly\n"
    got = classify(RawRun(1, None, False, out), is_setup=False, setup_configured=False)
    assert got[0] == "could_not_run" and "not a test failure" in got[1]
    assert classify(RawRun(1, None, False, "pyenv: python: command not found\n"), is_setup=False,
                    setup_configured=False)[0] == "could_not_run"


def test_a_real_compile_error_or_failing_test_stays_failed():
    err = "error[E0308]: mismatched types\nerror: could not compile `x`\n"
    assert classify(RawRun(101, None, False, err), is_setup=False, setup_configured=False)[0] == "failed"
    fail = "FAILED t.py::test_a\n1 failed in 0.1s\n"
    assert classify(RawRun(1, None, False, fail), is_setup=False, setup_configured=False)[0] == "failed"
    both = "rustup could not choose a version of cargo to run\n1 failed in 0.1s\n"
    assert classify(RawRun(1, None, False, both), is_setup=False, setup_configured=False)[0] == "failed"


# -- H6 and R-SV3 H2: python falls back --------------------------------------------------------------------------------


def wrapper(folder: Path, name: str) -> Path:
    """An executable `name` in folder that runs this test's own Python (a symlink would lose a venv)."""
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(f'#!/bin/sh\nexec "{PY}" "$@"\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@posix_only
@pytest.mark.parametrize("have, asked, ran", [("python3", "python", "python3"), ("python", "python3", "python")])
def test_python_falls_back_to_the_other_name(tmp_path, have, asked, ran):
    wrapper(tmp_path / "bin", have)
    step = Step("pytest", (asked, "-m", "pytest", "-q"), 60)
    got, note = rerun.python_fallback(step, {"PATH": str(tmp_path / "bin")}, tmp_path)
    assert got.argv == (ran, "-m", "pytest", "-q") and ran in note and asked in note


@posix_only
def test_python_falls_back_to_the_checkers_own_interpreter_last(tmp_path):
    step = Step("pytest", PYTEST, 60)
    got, note = rerun.python_fallback(step, {"PATH": str(tmp_path / "empty")}, tmp_path)
    assert got.argv == (PY, "-m", "pytest", "-q") and "the checker's own Python" in note


@posix_only
def test_a_python_that_is_there_and_any_other_program_are_left_alone(tmp_path):
    wrapper(tmp_path / "bin", "python")
    env = {"PATH": str(tmp_path / "bin")}
    step = Step("pytest", PYTEST, 60)
    assert rerun.python_fallback(step, env, tmp_path) == (step, None)
    other = Step("x", ("mytool", "--flag"), 60)
    assert rerun.python_fallback(other, {"PATH": str(tmp_path / "empty")}, tmp_path) == (other, None)
    pinned = Step("x", ("/opt/py/bin/python", "-m", "pytest"), 60)
    assert rerun.python_fallback(pinned, {"PATH": str(tmp_path / "empty")}, tmp_path) == (pinned, None)


@posix_only
def test_a_python3_only_machine_reaches_a_pass_and_the_report_says_which_ran(tmp_path, monkeypatch):
    git = subprocess.run(["which", "git"], capture_output=True, text=True, check=True).stdout.strip()
    bin_ = tmp_path / "bin"
    wrapper(bin_, "python3")
    os.symlink(git, bin_ / "git")
    monkeypatch.setenv("PATH", str(bin_))
    row = one(tmp_path, PASSING, argv=PYTEST)
    assert row.outcome == "pass" and "python3" in row.reason and row.argv == PYTEST


# -- H7: the pass or fail run keeps plugin autoload as the user has it -------------------------------------------------

PLUGIN = {
    "needsplug-1.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: needsplug\nVersion: 1.0\n",
    "needsplug-1.0.dist-info/entry_points.txt": "[pytest11]\nneedsplug = needsplug_mod\n",
    "needsplug_mod.py": "import pytest\n\n\n@pytest.fixture\ndef plug_value():\n    return 7\n",
    "tests/test_plug.py": "def test_plug(plug_value):\n    assert plug_value == 7\n",
}


def installed_plugin(tmp_path, files):
    """The plugin installed where a user has it: in the site-packages of a Python of its own (which still sees pytest).
    A plugin kept in the repo is not loaded: the repo's folder joins sys.path only after the plugins are."""
    venv = tmp_path / "venv"
    subprocess.run([PY, "-m", "venv", "--system-site-packages", str(venv)], check=True, capture_output=True)
    python = str(venv / ("Scripts" if os.name == "nt" else "bin") / "python")
    site_dir = subprocess.run([python, "-c", "import site; print(site.getsitepackages()[0])"], check=True,
                              capture_output=True, text=True).stdout.strip()
    for name, text in files.items():
        target = Path(site_dir, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return (python, "-m", "pytest", "-q")


def test_a_suite_that_needs_an_autoloaded_plugin_passes_and_shows_no_per_test_result(tmp_path):
    plugin = {k: v for k, v in PLUGIN.items() if not k.startswith("tests/")}
    row = one(tmp_path, {"tests/test_plug.py": PLUGIN["tests/test_plug.py"]}, argv=installed_plugin(tmp_path, plugin))
    assert row.outcome == "pass" and row.reason == rerun.PLUGIN_RUN
    assert row.per_test == () and row.exit_code == 0 and row.passed == 1


def test_a_suite_that_really_fails_still_fails_with_its_per_test_results(tmp_path):
    plugin = {k: v for k, v in PLUGIN.items() if not k.startswith("tests/")}
    row = one(tmp_path, {"tests/test_plug.py": "def test_plug(plug_value):\n    assert plug_value == 8\n"},
              argv=installed_plugin(tmp_path, plugin))
    assert row.outcome == "failed" and row.failed == 1
    assert [s for _, s in row.per_test] == ["fail"]


def test_a_plain_suite_runs_once_with_plugins_off_and_keeps_its_per_test_results(tmp_path):
    row = one(tmp_path, PASSING)
    assert row.outcome == "pass" and row.reason == "" and [s for _, s in row.per_test] == ["ok"]


# -- H8: exit 0 with failures, or with no results file, is not a pass --------------------------------------------------

EXIT_ZERO = (
    "import atexit\nimport os\n\n\ndef test_a():\n    atexit.register(os._exit, 0)\n\n\ndef test_b():\n    assert 0\n"
)


def test_a_pytest_run_that_exits_0_over_a_failed_test_is_failed(tmp_path):
    row = one(tmp_path, {"tests/test_a.py": EXIT_ZERO})
    assert row.exit_code == 0 and row.outcome == "failed" and "reports failures" in row.reason


def test_a_pytest_run_that_exits_0_with_no_results_file_is_could_not_run(tmp_path):
    row = one(tmp_path, {"tests/test_a.py": "import os\n\n\ndef test_a():\n    os._exit(0)\n"})
    assert row.outcome == "could_not_run" and "no readable results file" in row.reason


def test_the_results_file_alone_decides_what_the_output_hides(tmp_path):
    def check(xml: str):
        path = tmp_path / "r.xml"
        path.write_text(xml)
        return rerun._results_check(path)

    assert check('<testsuites><testsuite><testcase classname="a" name="b"><failure/></testcase></testsuite></testsuites>')[0] == "failed"
    assert check('<testsuites><testsuite><testcase classname="a" name="b"/></testsuite></testsuites>') is None
    assert check("<testsuites/>")[0] == "could_not_run"
    assert rerun._results_check(tmp_path / "gone.xml")[0] == "could_not_run"
    assert rerun._results_check(None) is None


def test_a_pytest_run_with_nothing_that_passed_is_could_not_run(tmp_path):
    row = one(tmp_path, {"tests/test_a.py": "import pytest\n\n\n@pytest.mark.skip\ndef test_a():\n    pass\n"})
    assert row.outcome == "could_not_run" and "no test passed" in row.reason


def test_a_clean_run_with_skips_and_xfails_beside_passes_is_a_pass(tmp_path):
    body = ("import pytest\n\n\ndef test_a():\n    pass\n\n\n@pytest.mark.skip\ndef test_b():\n    pass\n\n\n"
            "@pytest.mark.xfail\ndef test_c():\n    assert 0\n")
    assert one(tmp_path, {"tests/test_a.py": body}).outcome == "pass"


def test_jest_style_output_with_failures_and_exit_0_is_failed(tmp_path):
    out = "Tests:       3 failed, 2 passed, 5 total\n"
    assert classify(RawRun(0, None, False, out), is_setup=False, setup_configured=False)[0] == "failed"
    ok = "Tests:       5 passed, 5 total\n"
    assert classify(RawRun(0, None, False, ok), is_setup=False, setup_configured=False) == ("pass", "")
    assert classify(RawRun(0, None, False, "3 passed in 0.1s"), is_setup=False, setup_configured=False) == ("pass", "")
    assert classify(RawRun(0, None, False, "1 failed, 2 passed in 0.1s"), is_setup=False,
                    setup_configured=False)[0] == "failed"
    assert classify(RawRun(0, None, False, "all done\n"), is_setup=True, setup_configured=True) == ("pass", "")


def test_junit_counts_reads_failures_errors_skips_and_passes():
    xml = (b'<testsuites><testsuite><testcase classname="a" name="p"/><testcase classname="a" name="f"><failure/>'
           b'</testcase><testcase classname="a" name="e"><error/></testcase><testcase classname="a" name="s">'
           b"<skipped/></testcase></testsuite></testsuites>")
    assert junit_counts(xml) == (2, 1, 1)
    assert junit_counts(b"<not xml") is None
    assert junit_counts(b"<!DOCTYPE x><a/>") is None


# -- M1: build output is not uncommitted work ----------------------------------------------------------------------


@pytest.mark.parametrize("path", ["tests/__pycache__/t.cpython-313.pyc", "a.pyc", "node_modules/x/index.js",
                                  "crates/target/debug/x", ".DS_Store", "sub/.DS_Store"])
def test_build_output_is_default_ignored(path):
    assert detect.default_ignored(path)


@pytest.mark.parametrize("path", ["new.py", "notes.txt", "targets.py", "src/target.rs", "pycache.txt", "tests/test_a.py"])
def test_real_work_is_not_default_ignored(path):
    assert not detect.default_ignored(path)


def test_pycache_is_in_the_copy_but_not_among_the_uncommitted_files(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, PASSING, when=WHEN)
    write(repo, {"tests/__pycache__/t.pyc": "x", "new.py": "x = 1\n"})
    info = rerun.prepare_copy(repo, tmp_path / "copy")
    assert info.uncommitted == ("new.py",) and (tmp_path / "copy/tests/__pycache__/t.pyc").is_file()


def test_untracked_pycache_is_not_an_unattributed_hunk(tmp_path):
    from session_verdict.gitrepo import hunks_since

    repo = tmp_path / "repo"
    make_repo(repo, PASSING, when=WHEN)
    start = run(repo, "rev-parse", "HEAD").strip()
    write(repo, {"tests/__pycache__/t.pyc": "x", "new.py": "x = 1\n"})
    assert {h.path for h in hunks_since(repo, start)} == {"new.py"}


# -- M3: a failure the base already had ------------------------------------------------------------------------------

BASE_FILES = {"app.py": "def f():\n    return 2\n",
              "tests/test_app.py": "from app import f\n\n\ndef test_f():\n    assert f() == 2\n\n\ndef test_b():\n    assert 0\n"}


def after_session(tmp_path, extra, base_files=BASE_FILES):
    """A repo whose base commit holds base_files, then a session commit that adds extra; return (repo, base)."""
    repo = tmp_path / "repo"
    make_repo(repo, base_files, when=WHEN)
    base = run(repo, "rev-parse", "HEAD").strip()
    write(repo, extra)
    commit_all(repo, "session", WHEN)
    return repo, base


def test_a_test_that_already_fails_at_the_base_is_marked(tmp_path):
    repo, base = after_session(tmp_path, {"feature.py": "def g():\n    return 1\n",
                                          "tests/test_feature.py": "from feature import g\n\n\ndef test_g():\n    assert g()\n"})
    results, _ = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)), base)
    assert results[0].outcome == "failed" and results[0].fails_at_base is True


def test_a_test_the_session_broke_is_not_marked(tmp_path):
    repo, base = after_session(tmp_path, {"app.py": "def f():\n    return 3\n"},
                               {**BASE_FILES, "tests/test_app.py": BASE_FILES["tests/test_app.py"].replace("assert 0", "pass")})
    results, _ = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)), base)
    assert results[0].outcome == "failed" and results[0].fails_at_base is False


def test_a_new_failure_beside_an_old_one_is_not_marked(tmp_path):
    repo, base = after_session(tmp_path, {"tests/test_new.py": "def test_new():\n    assert 0\n"})
    results, _ = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)), base)
    assert results[0].outcome == "failed" and results[0].fails_at_base is False


def test_no_base_or_an_unknown_one_leaves_the_row_as_it_was(tmp_path):
    repo, _base = after_session(tmp_path, {"x.py": "x = 1\n"})
    setting = Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),))
    assert rerun_all(repo, setting)[0][0].fails_at_base is False
    assert rerun_all(repo, setting, "0" * 40)[0][0].fails_at_base is False


# -- M7: detection one level down and in the other usual places -----------------------------------------------------


def names(tmp_path, files):
    """The step names and arguments detection finds for files committed in a repo."""
    repo = tmp_path / "repo"
    make_repo(repo, files, when=WHEN)
    return [(s.name, s.argv) for s in detect.detect(detect.WorkTree(repo))]


@pytest.mark.parametrize("files", [
    {"test/test_a.py": "def test_a():\n    pass\n"},
    {"test_a.py": "def test_a():\n    pass\n"},
    {"a_test.py": "def test_a():\n    pass\n"},
    {"tests/a_test.py": "def test_a():\n    pass\n"},
])
def test_pytest_is_found_in_the_other_usual_places(tmp_path, files):
    assert [n for n, _ in names(tmp_path, files)] == ["pytest"]


def test_a_project_in_a_subfolder_is_found_and_run_there(tmp_path):
    found = names(tmp_path, {"backend/pyproject.toml": "[tool.pytest.ini_options]\n", "backend/tests/test_a.py": "x = 1\n",
                             "web/package.json": '{"scripts": {"test": "jest"}}', "docs/pom.xml": "<p/>"})
    assert found == [("pytest (backend)", ("python", "-m", "pytest", "-q")), ("npm test (web)", ("npm", "test"))]
    repo = tmp_path / "repo"
    assert [s.cwd for s in detect.detect(detect.WorkTree(repo))] == ["backend", "web"]


def test_a_top_level_project_is_detected_as_before_and_subfolders_are_not_added(tmp_path):
    found = names(tmp_path, {"pyproject.toml": "", "go.mod": "module x\n", "sub/Cargo.toml": ""})
    assert [n for n, _ in found] == ["pytest", "go test"]


def test_hidden_and_dash_folders_and_nothing_are_not_projects(tmp_path):
    assert names(tmp_path, {".venv/pyproject.toml": "", "-x/go.mod": "", "node_modules/a/package.json": "{}"}) == []


def test_a_folder_step_run_is_a_config_change_for_its_runner():
    steps = (Step("pytest (backend)", ("python", "-m", "pytest", "-q", "backend"), 600),)
    assert detect.config_changed(steps, ["backend/pytest.ini", "notes.txt"]) == ("backend/pytest.ini",)


def test_the_subfolder_run_reaches_a_pass_end_to_end(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"backend/pyproject.toml": "", "backend/app.py": "def f():\n    return 2\n",
                     "backend/tests/test_app.py": "from app import f\n\n\ndef test_f():\n    assert f() == 2\n"}, when=WHEN)
    steps = detect.detect(detect.WorkTree(repo))
    steps = tuple(Step(s.name, (PY, *s.argv[1:]), s.timeout, s.cwd) for s in steps)
    results, _ = rerun_all(repo, Setting((), steps))
    assert [(r.name, r.outcome) for r in results] == [("pytest (backend)", "pass")]


# -- R-SV2 L3: the number of steps and their total time are capped ----------------------------------------------------


def test_steps_past_the_cap_could_not_run(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    steps = tuple(Step(f"s{i}", (PY, "-c", "pass"), 30) for i in range(rerun._MAX_STEPS + 3))
    results, _ = rerun_all(repo, Setting((), steps))
    assert [r.outcome for r in results[: rerun._MAX_STEPS]] == ["pass"] * rerun._MAX_STEPS
    assert all(r.outcome == "could_not_run" and "limit" in r.reason for r in results[rerun._MAX_STEPS:])


def test_the_step_that_would_pass_the_total_time_cap_could_not_run(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    monkeypatch.setattr(rerun, "_MAX_SECONDS", 0)
    results, _ = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert results[0].outcome == "could_not_run" and "limit" in results[0].reason


def test_three_steps_within_the_caps_all_run(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    steps = tuple(Step(f"s{i}", (PY, "-c", "pass"), 30) for i in range(3))
    assert [r.outcome for r in rerun_all(repo, Setting((), steps))[0]] == ["pass"] * 3


# -- R-SV3 M2: SIGTERM stops the child, deletes the copy and leaves a partial result ------------------------------------

DRIVER = textwrap.dedent("""
    import sys, os, json
    sys.path.insert(0, {src!r})
    from pathlib import Path
    from session_verdict.rerun import rerun_all
    from session_verdict.setting import Setting, Step
    marker = {marker!r}
    steps = (Step("slow", (sys.executable, "-c", "import time; time.sleep(60)  # " + marker), 120),
             Step("later", (sys.executable, "-c", "pass"), 30))
    results, info = rerun_all(Path({repo!r}), Setting((), steps))
    print(json.dumps([[r.name, r.outcome, r.reason] for r in results]))
""")


def children_with(marker: str) -> list[int]:
    """Pids of live processes whose command line holds marker."""
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit() and int(entry) != os.getpid():
            try:
                if marker.encode() in Path(f"/proc/{entry}/cmdline").read_bytes():
                    state = Path(f"/proc/{entry}/stat").read_bytes().rsplit(b")", 1)[1].split()[0]
                    found += [int(entry)] * (state != b"Z")
            except OSError:
                continue
    return found


@posix_only
@pytest.mark.skipif(not os.path.isdir("/proc"), reason="needs /proc")
def test_sigterm_stops_the_child_deletes_the_copy_and_leaves_a_partial_result(tmp_path):
    import json
    import tempfile

    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    marker = "sv-sigterm-71.3382"
    src = str(Path(__file__).resolve().parent.parent / "src")
    script = tmp_path / "driver.py"
    script.write_text(DRIVER.format(src=src, marker=marker, repo=str(repo)))
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    proc = subprocess.Popen([PY, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**os.environ, "TMPDIR": str(tmp)})
    for _ in range(200):
        if children_with(marker):
            break
        time.sleep(0.05)
    assert children_with(marker)
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=60)
    assert proc.returncode == 0, err
    assert [r[:2] for r in json.loads(out)] == [["slow", "could_not_run"], ["later", "could_not_run"]]
    assert all("interrupted" in r[2] for r in json.loads(out))
    assert "interrupted" in err
    time.sleep(0.2)
    assert children_with(marker) == []
    assert [p for p in tmp.iterdir() if p.name.startswith("session-verdict-")] == []
    assert tempfile.gettempdir()


@posix_only
def test_the_handlers_are_put_back_after_a_run(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
    rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)) == before


def test_summarize_marks_exit_zero_contradictions_only_for_result_lines():
    assert summarize("Tests:       1 failed, 1 passed, 2 total\n").contradicted
    assert not summarize("make: *** [x] Error 1 (ignored)\n").contradicted
    assert not summarize("5 passed in 0.1s\n").contradicted


# -- v M4: the hint that a clean copy lacks ignored files ---------------------------------------------------------------


def test_ignored_files_the_copy_lacks_are_named_without_contents(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {".gitignore": ".env.test\nfixtures/local.json\ngen/\n.venv/\n__pycache__/\n", **PASSING}, when=WHEN)
    write(repo, {".env.test": "SECRET=1\n", "fixtures/local.json": "{}", "gen/data.txt": "x", ".venv/bin/python": "",
                 "tests/__pycache__/a.pyc": "x", "a/b/c/deep.json": "x"})
    info = rerun.prepare_copy(repo, tmp_path / "copy")
    assert info.ignored == (".env.test", "fixtures/local.json", "gen")
    assert "SECRET" not in repr(info)


def test_at_most_five_ignored_names_are_kept(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {".gitignore": "*.loc\n", "a.txt": "a\n"}, when=WHEN)
    write(repo, {f"f{i}.loc": "x" for i in range(9)})
    assert len(rerun.prepare_copy(repo, tmp_path / "copy").ignored) == 5


def test_the_hint_is_a_line_only_when_a_re_run_failed_and_never_moves_the_verdict():
    from test_verdict import COPY, HEAD, rr, run

    hinted = rerun.CopyInfo(HEAD, (), (), (".env.test", "fixtures/local.json"))
    failed = run(reruns=(rr("test", "failed", "exit 1"),), copy=hinted)
    plain = run(reruns=(rr("test", "failed", "exit 1"),), copy=COPY)
    assert failed.verdict == plain.verdict
    line = "The clean copy does not have these ignored files the tests may need: `.env.test`, `fixtures/local.json`."
    assert line in failed.attention and line not in plain.attention
    assert not any("ignored files" in a for a in run(reruns=(rr("test", "pass", ""),), copy=hinted).attention)
