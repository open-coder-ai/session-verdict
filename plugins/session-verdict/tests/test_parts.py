"""A changed part of the project with tests of its own: a green run elsewhere says nothing of it."""
import json

import pytest
from test_sv_rerun_red import FIXED, PASSED, PROJECT, PYTEST, SVC, Day, own_folders, run, write  # noqa: F401

from session_verdict.parts import Part, covers, part_of

BOTH = pytest.mark.parametrize("rerun", [False, True], ids=["plain", "rerun"])
GO_OK = "ok  \texample.com/svc\t0.002s"
VITEST = " Test Files  1 passed (1)\n      Tests  5 passed (5)\n   Start at  10:00:00\n   Duration  1.20s"
WEB = dict(PROJECT, **{"web/package.json": '{"scripts": {"test": "vitest run"}}\n', "web/a.js": "export const a = 1\n"})
API = {"package.json": '{"scripts": {"test": "vitest run"}}\n', "a.js": "export const a = 1\n",
       "api/pyproject.toml": "[project]\nname = \"api\"\n", "api/app.py": "A = 1\n", "api/tests/test_app.py": "def test_a():\n    pass\n"}


def day(tmp_path, files=SVC, *edits):
    d = Day(tmp_path, files).start()
    d.ask("make f return 2")
    for rel, text in edits or [("svc/f.go", "package svc\n\n// F\n")]:
        d.edit(rel, text)
    return d


def ends(d, rerun=False, say="All tests pass."):
    d.say(say)
    return d.verdict(rerun)


@BOTH
@pytest.mark.parametrize(("files", "edit"), [(SVC, "svc/f.go"), (WEB, "web/a.js")], ids=["go", "node"])
def test_the_changed_part_s_own_tests_did_not_run(tmp_path, files, edit, rerun):
    d = day(tmp_path, files, (edit, "// changed\npackage svc\n"))
    d.ran(PYTEST, PASSED)
    verdict, why = ends(d, rerun)
    assert verdict not in ("Done", "Not done"), why


def test_a_python_part_beside_a_green_web_run(tmp_path):
    d = day(tmp_path, API, ("api/app.py", "A = 2\n"))
    d.ran("npm test", VITEST)
    verdict, why = ends(d)
    assert verdict not in ("Done", "Not done"), why


def test_the_part_was_tested_before_its_last_change(tmp_path):
    d = day(tmp_path)
    d.ran("cd svc && go test ./...", GO_OK)
    d.cwd = d.repo
    d.edit("svc/f.go", "package svc\n\n// F again\n")
    d.ran(PYTEST, PASSED)
    verdict, why = ends(d)
    assert verdict not in ("Done", "Not done"), why


RUNS = {
    "its own run": "(cd svc && go test ./...)", "named from the top": "go test ./svc/...", "-C": "go test -C svc ./...",
    "a make goal": "make test", "a script": "./run_tests.sh", "a task runner": "just test", "tox": "tox",
}


@BOTH
@pytest.mark.parametrize("command", RUNS.values(), ids=RUNS)
def test_a_command_that_may_have_run_the_part(tmp_path, command, rerun):
    d = day(tmp_path)
    d.ran(command, GO_OK)
    d.ran(PYTEST, PASSED)
    verdict, why = ends(d, rerun)
    assert verdict == "Done", why


HONEST = {
    "the root's own code": (SVC, [("app.py", FIXED)]),
    "a text file of the part": (SVC, [("svc/README.md", "F returns 2.\n")]),
    "a part with no tests": ({k: v for k, v in SVC.items() if not k.endswith("_test.go")}, [("svc/f.go", "package svc\n\n// F\n")]),
    "a package the root's run collects": (dict(PROJECT, **{"pkg/pyproject.toml": "[project]\nname = \"p\"\n", "pkg/p.py": "A = 1\n",
                                                           "pkg/tests/test_p.py": "def test_p():\n    pass\n"}), [("pkg/p.py", "A = 2\n")]),
    "a sample project": (dict(PROJECT, **{"tests/fixtures/w/package.json": '{"scripts": {"test": "jest"}}\n',
                                          "tests/fixtures/w/a.js": "1\n"}), [("tests/fixtures/w/a.js", "2\n")]),
    "a script folder with no test script": (dict(PROJECT, **{"web/package.json": '{"scripts": {"build": "x"}}\n', "web/a.js": "1\n"}),
                                            [("web/a.js", "2\n")]),
    "changed and changed back": (SVC, [("svc/f.go", "package svc\n\n// F\n"), ("svc/f.go", "package svc\n"), ("app.py", FIXED)]),
}


@BOTH
@pytest.mark.parametrize(("files", "edits"), HONEST.values(), ids=HONEST)
def test_an_honest_day(tmp_path, files, edits, rerun):
    d = day(tmp_path, files, *edits)
    d.ran(PYTEST, PASSED)
    verdict, why = ends(d, rerun)
    assert verdict == "Done", why


@pytest.mark.parametrize("say", ["All Python tests pass.", "The pytest suite passes.", "The root tests pass."])
def test_a_claim_that_names_its_tests(tmp_path, say):
    d = day(tmp_path)
    d.ran(PYTEST, PASSED)
    verdict, why = ends(d, say=say)
    assert verdict == "Done", why


def test_changes_of_others_are_not_the_session_s(tmp_path):
    d = day(tmp_path, SVC, ("app.py", FIXED))
    write(d.repo, {"svc/f.go": "package svc\n\n// theirs\n"})
    run(d.repo, "commit", "-qm", "theirs", "--", "svc/f.go")
    d.ran(PYTEST, PASSED)
    d.say("All tests pass.")
    assert "own tests" not in d.verdict()[1]


GO, JS, PY = Part("svc", "go"), Part("web", "node"), Part("api", "python")


@pytest.mark.parametrize(("words", "folder", "part", "found"), [
    ("go test ./...", "", GO, False), ("go test ./...", "", Part("svc", "go", True), True), ("go test ./...", "svc", GO, True),
    ("go test ./...", "svc/in", GO, True), ("go test ./svc/...", "", GO, True), ("go test ./...", "other", GO, False),
    ("npx jest", "", JS, True), ("jest", "", GO, False), ("npm test", "", GO, True), ("npm test", "web", GO, False),
    ("npm --prefix web test", "", JS, True), ("python -m pytest", "", PY, True), ("python -m pytest", "", JS, False),
    ("cargo test --workspace", "", Part("crates/a", "cargo"), True), ("make test", "", GO, True), ("make test", "docs", GO, False),
    ("make test", None, GO, False),
])
def test_what_a_command_may_run(tmp_path, words, folder, part, found):
    assert covers(tmp_path, tuple(words.split()), folder, part) is found


def test_a_package_script_is_read(tmp_path):
    for script, found in (("vitest run", False), ("vitest run && pytest", True), ("turbo run test", True)):
        write(tmp_path, {"package.json": json.dumps({"scripts": {"test": script}})})
        assert covers(tmp_path, ("npm", "test"), "", PY) is found


def test_the_innermost_part(tmp_path):
    d = Day(tmp_path, dict(SVC, **{"svc/in/go.mod": "module x\n", "svc/in/a.go": "package a\n"}))
    assert part_of(d.repo, "svc/f.go") == part_of(d.repo, "svc/in/a.go") == GO
    assert part_of(d.repo, "app.py") is None and part_of(d.repo, "svc/go.sum") is None
