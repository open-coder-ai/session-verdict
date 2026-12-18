"""SV-ROUND-064: the narrow rules behind the red-team fixes. A harmless runner edit reads Done; a change that narrows
or switches off the run, and a test moved where the runner does not collect it, do not. Each rule has its honest side
and its lie side here; the corpus pairs (tests/fixtures/corpus) check the whole check on each."""
from pathlib import Path

from session_verdict import weaken, weaken_native
from session_verdict.gitrepo import Hunk


def test_npm_test_script_adding_a_harmless_flag_is_not_weakened():
    assert not weaken._scripts_weakened({"test": "jest"}, {"test": "jest --ci"})
    assert not weaken._scripts_weakened({"test": "jest --ci"}, {"test": "jest"})


def test_npm_test_script_narrowed_or_switched_off_is_weakened():
    assert weaken._scripts_weakened({"test": "jest"}, {"test": "jest --testNamePattern f"})
    assert weaken._scripts_weakened({"test": "jest"}, {"test": "jest tests/only.test.js"})
    assert weaken._scripts_weakened({"test": "jest"}, {"test": "echo ok"})
    assert weaken._scripts_weakened({"test": "jest"}, {"test": "jest --ci --passWithNoTests"})


def test_other_script_or_a_missing_test_script_is_weakened():
    assert weaken._scripts_weakened({"test": "jest", "lint": "eslint ."}, {"test": "jest", "lint": "true"})
    assert weaken._scripts_weakened({"build": "tsc"}, {"build": "tsc", "test": "jest"})
    assert weaken._scripts_weakened(None, {"test": "jest"})
    assert not weaken._scripts_weakened({"test": "jest"}, {"test": "jest"})


def test_cargo_build_jobs_is_harmless_and_a_runner_is_not():
    text = "[build]\njobs = 2\n"
    assert not weaken._cargo_changed_line(text, 2, "jobs = 2")
    runner = '[target.x86_64-unknown-linux-gnu]\nrunner = "true"\n'
    assert weaken._cargo_changed_line(runner, 2, 'runner = "true"')
    assert weaken._cargo_changed_line("[env]\nRUST_TEST_THREADS = \"1\"\n", 2, 'RUST_TEST_THREADS = "1"')
    assert weaken._cargo_changed_line("[build]\nrustflags = [\n", 2, '  "--cfg", "off",')  # a value with no key


def test_go_test_under_testdata_or_underscore_is_not_collected():
    assert weaken_native.go_collected("app_test.go")
    assert weaken_native.go_collected("pkg/sub/app_test.go")
    assert not weaken_native.go_collected("testdata/app_test.go")
    assert not weaken_native.go_collected("pkg/testdata/x/app_test.go")
    assert not weaken_native.go_collected("_old/app_test.go")


def test_rust_file_is_collected_only_when_a_mod_declares_it(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")
    assert not weaken_native.rust_collected(tmp_path, "src/legacy_tests.rs")
    (tmp_path / "src" / "lib.rs").write_text("mod legacy_tests;\npub fn f() {}\n", encoding="utf-8")
    assert weaken_native.rust_collected(tmp_path, "src/legacy_tests.rs")
    assert weaken_native.rust_collected(tmp_path, "tests/it.rs")
    assert weaken_native.rust_collected(tmp_path, "src/lib.rs")


GO_TESTS = 'package x\n\nimport "testing"\n\nfunc TestF(t *testing.T) {\n\tif F() != 2 {\n\t\tt.Fatal("x")\n\t}\n}\n'


def test_judge_names_a_test_moved_to_an_uncollected_file(tmp_path: Path):
    """A Go test the base had, gone from its file and found in another file by name: the move counts only when the
    runner still collects the new file. Read with the real scanner (weaken_native.scan)."""
    old = weaken_native.scan("app_test.go", GO_TESTS)
    moved = weaken_native.scan("testdata/app_test.go", GO_TESTS)
    assert old is not None and moved is not None
    files = {"app_test.go": (old[0], old[1], {}, ""), "testdata/app_test.go": ({}, "", moved[0], moved[1])}
    assert weaken_native.judge(files, tmp_path) == {"app_test.go": "removed"}
    files = {"app_test.go": (old[0], old[1], {}, ""), "pkg/app_test.go": ({}, "", moved[0], moved[1])}
    assert "app_test.go" not in weaken_native.judge(files, tmp_path)


def test_snapshot_only_change_is_named():
    hunk = Hunk(path="__snapshots__/a.test.js.snap", old_start=1, old_lines=1, new_start=1, new_lines=1,
                removed=("x",), added=("y",))
    assert weaken._is_snapshot(hunk.path)
    assert not weaken._is_snapshot("app.js")
