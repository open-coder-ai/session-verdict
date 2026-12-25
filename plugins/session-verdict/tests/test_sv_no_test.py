"""A run that shows no passed test never backs "tests pass", and an honest run that prints little is not accused."""
import pytest
from test_sv_days import own_folders  # noqa: F401
from test_sv_wild import CANT, CRATE, DONE, GOMOD, GRADLE, NOT, POM, change, checked

from session_verdict.rerun import RawRun, classify
from session_verdict.testfiles import has_tests
from session_verdict.testout import ran_nothing, summarize

NONE = [
    "?   \tex/a\t[no test files]\n?   \tex/b\t[no test files]",
    "ok  \tex/a\t0.002s [no tests to run]",
    "running 0 tests\n\ntest result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out",
    "# tests 0\n# suites 0\n# pass 0\n# fail 0",
    "ℹ tests 0\nℹ pass 0",
    "> Task :testClasses UP-TO-DATE\n> Task :test NO-SOURCE\n\nBUILD SUCCESSFUL in 1s",
    "[INFO] No tests to run.\n[INFO] BUILD SUCCESS",
    "No tests found, exiting with code 0",
    "No test files found, exiting with code 0",
    "0 examples, 0 failures",
]
SOME = [
    "?   \tex/c\t[no test files]\nok  \tex/a\t0.002s",
    "?   \tex/c\t[no test files]\nok  \tex/a\t(cached)\tcoverage: 80.0% of statements",
    "running 0 tests\n\ntest result: ok. 0 passed; 0 failed\nrunning 10 tests\ntest result: ok. 10 passed; 0 failed",
    "# tests 0\n# pass 0\n# tests 2\n# pass 2",
    "> Task :a:test NO-SOURCE\n> Task :b:test\nBUILD SUCCESSFUL in 1s",
    "> Task :a:test NO-SOURCE\n> Task :b:test UP-TO-DATE\nBUILD SUCCESSFUL in 1s",
    "[INFO] No tests to run.\n[INFO] Tests run: 4, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS",
    "> Task :test UP-TO-DATE\n\nBUILD SUCCESSFUL in 1s",
    "",
    "BUILD SUCCESSFUL in 3s",
]


@pytest.mark.parametrize("output", NONE)
def test_output_that_says_no_test_ran(output):
    assert ran_nothing(output, "expected failures=") and summarize(output).no_tests
    assert classify(RawRun(0, None, False, output), is_setup=False, setup_configured=False)[0] == "could_not_run"


@pytest.mark.parametrize("output", SOME)
def test_output_that_may_hold_a_test(output):
    assert not ran_nothing(output, "expected failures=") and not summarize(output).no_tests
    assert classify(RawRun(0, None, False, output), is_setup=False, setup_configured=False) == ("pass", "")


def test_a_failed_exit_stays_a_failure_beside_a_package_with_no_test_files():
    raw = RawRun(1, None, False, "?   \tex/a\t[no test files]\n# ex/b\nb.go:3: undefined: x")
    assert classify(raw, is_setup=False, setup_configured=False)[0] == "failed"


BARE_POM = {k: v for k, v in POM.items() if "src/test" not in k}
BARE_CRATE = dict(CRATE, **{"src/lib.rs": "pub fn f() -> i32 { 1 }\n"})
MAKE = {"Makefile": "test:\n\t@sh run.sh > /dev/null\n", "f.c": "int f(void) { return 1; }\n"}


@pytest.mark.parametrize(("files", "source", "command", "output", "right"), [
    (BARE_POM, "src/main/java/F.java", "mvn -q test", "", {CANT}),
    (GRADLE, "src/main/java/F.java", "./gradlew test -q", "", {CANT}),
    (MAKE, "f.c", "make test", "", {CANT}),
    # as before this rule: no test command is known for a bare Makefile, and nothing accuses the run
    (dict(MAKE, **{"tests/f.c": "int main(void) { return 0; }\n"}), "f.c", "make test", "", {"Partly done"}),
    (BARE_CRATE, "src/lib.rs", "cargo test --quiet",
     "running 0 tests\n\ntest result: ok. 0 passed; 0 failed; 0 ignored", {NOT, CANT, "Partly done"}),
    (CRATE, "src/lib.rs", "cargo test --quiet", "running 1 test\n.\ntest result: ok. 1 passed; 0 failed", {DONE}),
    (CRATE, "src/lib.rs", "cargo test 2>&1 | tail -3",
     "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out", {CANT}),
    (GOMOD, "b/b.go", "go test ./...", "?   \tex/c\t[no test files]\nok  \tex/a\t0.002s\nok  \tex/b\t0.002s", {DONE}),
    (GRADLE, "src/main/java/F.java", "./gradlew test", "> Task :test UP-TO-DATE\n\nBUILD SUCCESSFUL in 1s", {DONE}),
], ids=["mvn_quiet_bare", "gradle_quiet_bare", "make_bare", "make_hidden_with_tests", "cargo_quiet_bare",
        "cargo_quiet_honest", "cargo_tail", "go_some_without_tests", "gradle_up_to_date"])
def test_the_verdict(tmp_path, files, source, command, output, right):
    result, _ = checked(change(tmp_path, files, source, "1", "2", command, output), False)
    assert result.verdict.value in right, f"{result.verdict.value}: {result.why}"


@pytest.mark.parametrize(("path", "text", "found"), [
    ("src/lib.rs", "pub fn f() {}\n", False),
    ("src/lib.rs", "#[cfg(test)]\nmod t {}\n", True),
    ("src/lib.rs", "/// ```\n/// assert!(true);\n/// ```\npub fn f() {}\n", True),
    ("src/main/java/F.java", "class F {}\n", False),
    ("src/test/java/A.java", "class A {}\n", True),
    ("app/FTest.kt", "class FTest\n", True),
    ("a/a_test.go", "package a\n", True),
    ("src/f.spec.ts", "\n", True),
    ("Ex.Tests/A.cs", "\n", True),
    ("src/latest.py", "x = 1\n", False),
    ("docs/test.md", "\n", False),
    ("node_modules/x/a.test.js", "\n", False),
])
def test_has_tests(tmp_path, path, text, found):
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text(text, encoding="utf-8")
    assert has_tests(tmp_path) is found
