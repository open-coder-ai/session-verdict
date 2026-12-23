"""F-SV-UNITTEST: a repo whose tests use only the standard library's unittest is detected and re-run, and its summary
(`Ran N tests`, OK or FAILED) is the evidence. The owner's `tally` layout (tests/unit, tests/invariants, tests/e2e, no
__init__.py, no pytest configuration) is the model."""
import json
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, sha, write
from htmltext import report_text

from session_verdict.cli import main
from session_verdict.detect import BaseTree, WorkTree, detect
from session_verdict.rerun import rerun_all
from session_verdict.setting import Setting, Step

SID = "5c1d2e3f-0000-4000-8000-0000000000e1"
WHEN = "2026-12-01T09:00:00Z"
PASS = ("import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(1, 1)\n\n"
        "    def test_b(self):\n        self.assertTrue(True)\n")
FAIL = PASS.replace("assertTrue(True)", "assertTrue(False)")
LAYOUT = {f"tests/{d}/test_{d}.py": PASS for d in ("unit", "invariants", "e2e")}
RUNS = [("unittest (tests/e2e)", "tests/e2e"), ("unittest (tests/invariants)", "tests/invariants"),
        ("unittest (tests/unit)", "tests/unit")]


def found(tmp_path, files, kind="work"):
    """(name, argv) of each step detected for files committed in a repo, read as the tree or as the commit."""
    repo = tmp_path / "repo"
    head = make_repo(repo, files, when=WHEN)
    tree = WorkTree(repo) if kind == "work" else BaseTree(repo, head)
    return [(s.name, s.argv) for s in detect(tree)]


def argv(folder, top=False):
    """The fixed argument list for one folder."""
    return ("python", "-m", "unittest", "discover", "-s", folder, *(("-t", ".") if top else ()))


@pytest.mark.parametrize("kind", ["work", "base"])
def test_the_owners_layout_is_one_run_for_each_folder_that_holds_tests(tmp_path, kind):
    assert found(tmp_path, LAYOUT, kind) == [(name, argv(folder)) for name, folder in RUNS]


def test_a_flat_tests_folder_is_one_run(tmp_path):
    assert found(tmp_path, {"tests/test_a.py": PASS, "tests/helper.py": "x = 1\n"}) == [("unittest", argv("tests"))]


def test_test_files_named_with_no_underscore_count(tmp_path):
    assert found(tmp_path, {"tests/testing.py": PASS}) == [("unittest", argv("tests"))]


def test_packages_are_one_discover_from_the_top_with_the_repo_as_top_level(tmp_path):
    files = {f"tests/{d}/test_{d}.py": PASS for d in ("unit", "e2e")}
    files.update({"tests/__init__.py": "", "tests/unit/__init__.py": "", "tests/e2e/__init__.py": ""})
    assert found(tmp_path, files) == [("unittest", argv("tests", top=True))]


def test_a_folder_that_is_not_a_package_never_gets_the_top_level_option(tmp_path):
    """unittest refuses `-t .` for a folder with no __init__.py and finds nothing below one."""
    files = {**LAYOUT, "tests/__init__.py": "", "tests/unit/__init__.py": ""}
    assert dict(found(tmp_path, files))["unittest (tests/unit)"] == argv("tests/unit", top=True)
    assert dict(found(tmp_path, files))["unittest (tests/e2e)"] == argv("tests/e2e")


def test_a_project_in_a_subfolder_is_run_there(tmp_path):
    steps = detect(WorkTree(_repo(tmp_path, {f"backend/{k}": v for k, v in LAYOUT.items()})))
    assert [s.name for s in steps] == [f"unittest (backend: {f})" for _, f in RUNS]
    assert {s.cwd for s in steps} == {"backend"} and steps[0].argv == argv("tests/e2e")


def _repo(tmp_path, files):
    repo = tmp_path / "repo"
    make_repo(repo, files, when=WHEN)
    return repo


# -- when pytest keeps the job (the false-positive rule) ----------------------------------------------------------------

PYTEST_STYLE = {"tests/test_a.py": "def test_a():\n    assert 1 + 1 == 2\n"}


FLAT = {"tests/test_a.py": PASS}


@pytest.mark.parametrize(("label", "files"), [
    ("pytest.ini", {**LAYOUT, "pytest.ini": "[pytest]\n"}),
    ("a conftest.py in tests", {**FLAT, "tests/conftest.py": "x = 1\n"}),
    ("a conftest.py at the top", {**FLAT, "conftest.py": "x = 1\n"}),
    ("[tool.pytest] in pyproject.toml", {**FLAT, "pyproject.toml": "[tool.pytest.ini_options]\ntestpaths = ['tests']\n"}),
    ("[tool:pytest] in setup.cfg", {**FLAT, "setup.cfg": "[tool:pytest]\n"}),
    ("pytest in tox.ini", {**FLAT, "tox.ini": "[testenv]\ncommands = pytest\n"}),
], ids=lambda v: v if isinstance(v, str) else "")
def test_a_repo_with_pytest_configured_still_runs_pytest(tmp_path, label, files):
    assert found(tmp_path, files) == [("pytest", ("python", "-m", "pytest", "-q"))]


@pytest.mark.parametrize(("label", "files"), [
    ("pytest style functions", PYTEST_STYLE),
    ("a pytest import in a unittest file", {"tests/test_a.py": PASS + "import pytest\n"}),
    ("one unittest file and one pytest-style file", {"tests/test_a.py": PASS, "tests/test_b.py": PYTEST_STYLE["tests/test_a.py"]}),
], ids=lambda v: v if isinstance(v, str) else "")
def test_tests_that_are_not_all_unittest_keep_the_pytest_rule(tmp_path, label, files):
    assert found(tmp_path, files) == [("pytest", ("python", "-m", "pytest", "-q"))]


def test_a_pytest_style_file_in_another_folder_keeps_unittest_out(tmp_path):
    files = {**LAYOUT, "tests/unit/test_x.py": "def test_x():\n    pass\n"}
    assert not any(n.startswith("unittest") for n, _ in found(tmp_path, files))


def test_a_packaging_file_with_no_pytest_in_it_does_not_hide_unittest(tmp_path):
    files = {**LAYOUT, "pyproject.toml": "[project]\nname = 'tally'\n"}
    assert [n for n, _ in found(tmp_path, files)] == [n for n, _ in RUNS]


def test_other_runners_are_still_detected_beside_unittest(tmp_path):
    names = [n for n, _ in found(tmp_path, {**LAYOUT, "go.mod": "module x\n"})]
    assert names == [n for n, _ in RUNS] + ["go test"]


@pytest.mark.parametrize("files", [
    {"tests/helper.py": "x = 1\n"},
    {"tests/unit/data.txt": "x\n"},
    {"tests/a/b/test_deep.py": PASS},
    {"src/test_a.py.bak": PASS},
], ids=["no test file", "no python file", "two levels down", "not a test file"])
def test_an_empty_tests_folder_detects_nothing(tmp_path, files):
    assert found(tmp_path, files) == []


# -- the run ------------------------------------------------------------------------------------------------------------


def local(steps):
    """The detected steps run with this interpreter."""
    return tuple(Step(s.name, (sys.executable, *s.argv[1:]), s.timeout, s.cwd) for s in steps)


def rerun(tmp_path, files):
    """The results of re-running what detection finds for these files."""
    repo = _repo(tmp_path, files)
    results, _ = rerun_all(repo, Setting((), local(detect(WorkTree(repo)))))
    return results


def test_the_owners_layout_re_runs_all_three_folders_and_counts_each(tmp_path):
    results = rerun(tmp_path, LAYOUT)
    assert [(r.name, r.outcome, r.passed, r.failed) for r in results] == [(n, "pass", 2, 0) for n, _ in RUNS]


def test_a_failing_unittest_is_a_failed_run_with_its_counts(tmp_path):
    results = rerun(tmp_path, {**LAYOUT, "tests/e2e/test_e2e.py": FAIL})
    by = {r.name: r for r in results}
    assert by["unittest (tests/e2e)"].outcome == "failed" and (by["unittest (tests/e2e)"].passed, by["unittest (tests/e2e)"].failed) == (1, 1)
    assert by["unittest (tests/unit)"].outcome == "pass"


def test_a_test_that_errors_is_a_failed_run(tmp_path):
    boom = PASS.replace("self.assertTrue(True)", "raise RuntimeError('x')")
    (result,) = rerun(tmp_path, {"tests/test_a.py": boom})
    assert result.outcome == "failed"


def test_packages_run_in_one_discover_and_count_every_folder(tmp_path):
    files = {f"tests/{d}/test_{d}.py": PASS for d in ("unit", "e2e")}
    files.update({"tests/__init__.py": "", "tests/unit/__init__.py": "", "tests/e2e/__init__.py": ""})
    (result,) = rerun(tmp_path, files)
    assert (result.name, result.outcome, result.passed) == ("unittest", "pass", 4)


def test_skipped_tests_are_not_passes_but_the_rest_are(tmp_path):
    skip = PASS + "\n    @unittest.skip('later')\n    def test_c(self):\n        pass\n"
    (result,) = rerun(tmp_path, {"tests/test_a.py": skip})
    assert (result.outcome, result.passed, result.skipped) == ("pass", 2, 1)


def test_all_skipped_is_not_a_pass(tmp_path):
    only = "import unittest\n\n\n@unittest.skip('later')\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n"
    (result,) = rerun(tmp_path, {"tests/test_a.py": only})
    assert result.outcome == "could_not_run" and "no test passed" in result.reason


def raw_run(output, code=0):
    """What a step that printed this and exited with this code is judged as, for a `python -m unittest` step."""
    from session_verdict.rerun import RawRun, _judge
    step = Step("unittest", ("python", "-m", "unittest", "discover", "-s", "tests"), 60)
    return _judge(RawRun(code, None, False, output, 60), step, Path("."), None, False)


def test_exit_zero_with_no_ran_line_is_not_a_pass():
    outcome, reason = raw_run("all good\n")
    assert outcome == "could_not_run" and "Ran N tests" in reason


def test_exit_zero_with_parsed_failures_is_failed():
    assert raw_run("Ran 3 tests in 0.1s\n\nFAILED (failures=1)\n")[0] == "failed"


def test_ran_zero_tests_is_nothing_collected():
    assert raw_run("Ran 0 tests in 0.000s\n\nNO TESTS RAN\n")[0] == "could_not_run"
    assert raw_run("Ran 0 tests in 0.000s\n\nOK\n")[0] == "could_not_run"


def test_a_good_summary_is_a_pass():
    assert raw_run("..\nRan 2 tests in 0.001s\n\nOK\n") == ("pass", "")


def test_a_nonzero_exit_is_failed():
    assert raw_run("Ran 2 tests in 0.1s\n\nFAILED (failures=1)\n", code=1)[0] == "failed"


def test_other_runners_are_not_held_to_the_unittest_summary():
    from session_verdict.rerun import RawRun, _judge
    step = Step("go test", ("go", "test", "./..."), 60)
    assert _judge(RawRun(0, None, False, "ok  \tx\t0.1s\n", 60), step, Path("."), None, False)[0] == "pass"


# -- end to end ---------------------------------------------------------------------------------------------------------


def checked(tmp_path, repo, claim, *extra):
    """Run `check` on a session that ran the suite the way the owner's CI does; return (report, record)."""
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("add the totals")
    w.bash("python3 -m unittest discover -s tests/unit", "Ran 2 tests in 0.001s\n\nOK")
    w.say(claim)
    w.finish()
    out = tmp_path / "state" / "session-verdict" / SID
    assert main(["check", "--session", SID, "--repo", str(repo), "--rerun", *extra]) == 0
    return report_text(out / "session-verdict-report.html"), json.loads((out / "record.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def session(tmp_path, base, work):
    """A repo at base with the work committed on top; return (repo, base sha)."""
    repo = _repo(tmp_path, base)
    start = sha(repo)
    write(repo, work)
    commit_all(repo, "the work", "2026-12-01T10:00:00Z")
    return repo, start


def test_a_passing_session_in_the_owners_layout_is_re_run_in_all_three_folders(tmp_path):
    repo, start = session(tmp_path, {"app.py": "x = 1\n", **LAYOUT}, {"app.py": "x = 2\n"})
    report, record = checked(tmp_path, repo, "All tests pass.", "--base", start)
    assert [(r["name"], r["outcome"]) for r in record["reruns"]] == [(n, "pass") for n, _ in RUNS]
    assert record["verdict"] == "Done" and report.startswith("# Session verdict: Done")
    assert "no test command was found" not in report


def test_a_failing_unittest_session_is_not_done(tmp_path):
    repo, start = session(tmp_path, {"app.py": "x = 1\n", **LAYOUT}, {"app.py": "x = 2\n", "tests/unit/test_unit.py": FAIL})
    report, record = checked(tmp_path, repo, "All tests pass.", "--base", start)
    assert "failed" in [r["outcome"] for r in record["reruns"]]
    assert record["verdict"] == "Not done" and report.startswith("# Session verdict: Not done")


def test_a_tests_folder_with_no_test_files_still_cannot_tell(tmp_path):
    repo, start = session(tmp_path, {"app.py": "x = 1\n", "tests/helper.py": "x = 1\n"}, {"app.py": "x = 2\n"})
    _, record = checked(tmp_path, repo, "Everything works.", "--base", start)
    assert record["reruns"] == [] and record["verdict"] == "Can't tell"
