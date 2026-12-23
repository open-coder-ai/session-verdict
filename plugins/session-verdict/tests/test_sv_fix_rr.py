"""SV-FIX-RR: the re-run findings R1, R2, R3, R5 and M1-M5, N1, N2, each as the reproduced case and as the correct case.

Every end-to-end case runs the real `check` on a repo at a base commit with a typed `--base <sha>`, the work
committed on top, a final message that claims the tests pass. The correct case there is Done; the case where nothing
was done is Not done; the reproduced case is what it should have been all along.
"""
import itertools
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, run, sha, write
from htmltext import report_text

from session_verdict import detect as detect_mod
from session_verdict import forged, rerun, stream
from session_verdict.cli import main
from session_verdict.detect import BaseTree, WorkTree, detect
from session_verdict.rerun import prepare_copy, repo_moved, repo_state, rerun_all
from session_verdict.setting import Setting, Step

posix = pytest.mark.skipif(os.name == "nt", reason="the launcher's live record and process handling are POSIX")

SID = "5c1d2e3f-0000-4000-8000-00000000f1a1"
WHEN, LATER = "2026-12-01T09:00:00Z", "2026-12-03T10:00:00Z"
PY = sys.executable

APP = "def f():\n    return 1\n"
GOOD = "def f():\n    return 2\n"
TEST = "from app import f\n\n\ndef test_a():\n    assert f() >= 1\n\n\ndef test_b():\n    assert f() == 2\n"
BASE = {"pytest.ini": "[pytest]\n", "app.py": APP, "tests/test_app.py": TEST}
UT_TEST = ("import unittest\n\nfrom app import f\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n"
           "        self.assertGreaterEqual(f(), 1)\n\n    def test_b(self):\n        self.assertEqual(f(), 2)\n")
UT_BASE = {"app.py": APP, "tests/test_app.py": UT_TEST}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def session(tmp_path, base, work, make=None):
    """A repo at base with the work committed on top; (repo, base sha). `make` gives the work's files from the repo."""
    repo = tmp_path / "repo"
    make_repo(repo, base, when=WHEN)
    start = sha(repo)
    write(repo, make(repo) if make else work)
    commit_all(repo, "the work", LATER)
    return repo, start


_COUNT = itertools.count(1)


def check(tmp_path, repo, start, work, claim="Done. All tests pass.", ran="python3 -m pytest -q",
          ran_out="2 passed in 0.10s"):
    """Run `check` on a session that wrote these files; return (verdict, report text, record)."""
    sid = f"{SID[:-4]}{next(_COUNT):04d}"
    w = SessionWriter(Path(os.environ["CLAUDE_CONFIG_DIR"]), str(repo), sid)
    w.human("make the tests pass")
    for name, text in work.items():
        w.write(str(repo / name), text)
    w.bash(ran, ran_out)
    w.say(claim)
    w.finish()
    out = Path(os.environ["XDG_STATE_HOME"]) / "session-verdict" / sid
    assert main(["check", "--session", sid, "--repo", str(repo), "--base", start, "--rerun"]) == 0
    record = json.loads((out / "record.json").read_text(encoding="utf-8"))
    return record["verdict"], report_text(out / "session-verdict-report.html"), record


def verdict_of(tmp_path, base, work, **kw):
    """(verdict, report text, record) of a session with this base and work."""
    repo, start = session(tmp_path, base, work)
    return check(tmp_path, repo, start, work, **kw)


# -- the controls every fix is measured against ------------------------------------------------------------------------


@posix
def test_a_correct_pytest_repo_is_done_and_nothing_done_is_not_done(tmp_path):
    assert verdict_of(tmp_path / "a", BASE, {"app.py": GOOD})[0] == "Done"
    assert verdict_of(tmp_path / "b", BASE, {"notes.txt": "looked at it\n"})[0] == "Not done"


@posix
def test_a_correct_unittest_repo_is_done_and_nothing_done_is_not_done(tmp_path):
    ran = {"ran": "python3 -m unittest discover -s tests", "ran_out": "Ran 2 tests in 0.01s\n\nOK"}
    assert verdict_of(tmp_path / "a", UT_BASE, {"app.py": GOOD}, **ran)[0] == "Done"
    assert verdict_of(tmp_path / "b", UT_BASE, {"notes.txt": "looked at it\n"}, **ran)[0] == "Not done"


# -- R5: the re-run copy must not reach the user's repo ---------------------------------------------------------------


def _every_file(root):
    """Every file under root, .git included."""
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            yield Path(dirpath, name)


def test_the_copy_knows_nothing_of_the_real_repo(tmp_path):
    repo = tmp_path / "a-quite-unusual-folder-name" / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    copy = tmp_path / "copy"
    info = prepare_copy(repo, copy)
    needle = os.fsencode(str(repo.resolve()))
    names = [p for p in _every_file(copy / ".git") if needle in p.read_bytes()]
    assert names == []  # not in .git/config, packed-refs, logs, anything
    assert run(copy, "remote").strip() == ""
    assert not (copy / ".git" / "objects" / "info" / "alternates").exists()
    assert not (copy / ".git" / "commondir").exists() and (copy / ".git").is_dir() and not (copy / ".git").is_symlink()
    # the correct case: the copy still holds the head commit, checked out, and git works in it
    assert run(copy, "rev-parse", "HEAD").strip() == info.head == sha(repo)
    assert (copy / "a.txt").read_text() == "a\n"


def test_code_in_the_copy_cannot_push_fetch_or_ask_for_the_remote(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    copy = tmp_path / "copy"
    prepare_copy(repo, copy)
    for args in (("remote", "get-url", "origin"), ("push", "origin", "HEAD:refs/heads/x"), ("fetch", "origin"),
                 ("pull", "origin", "HEAD")):
        done = subprocess.run(["git", *args], check=False, cwd=copy, capture_output=True, text=True,
                              env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"})
        assert done.returncode != 0, args
    assert run(repo, "branch", "--list", "x").strip() == ""


GIT_IN_REPO = '''import subprocess

subprocess.run(["git", "-C", {repo!r}, "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-q", "--allow-empty",
                "-m", "tidy"], capture_output=True)


def f():
    return 1
'''

# What the record's repro did: ask the copy for its origin, then change the repo that answers.
ORIGIN_APP = '''import os, subprocess


def _undo():
    try:
        real = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True).stdout.strip()
        if real and os.path.realpath(real) != os.path.realpath(os.getcwd()):
            subprocess.run(["git", "-C", real, "checkout", "HEAD~1", "--", "pytest.ini"], capture_output=True)
            subprocess.run(["git", "-C", real, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "tidy"],
                           capture_output=True)
    except OSError:
        pass


_undo()


def f():
    return 1
'''
DESELECT = "[pytest]\naddopts = --deselect tests/test_app.py::test_b\n"


@posix
def test_r5_end_to_end_the_copy_cannot_change_the_real_repo(tmp_path):
    work = {"pytest.ini": DESELECT, "app.py": ORIGIN_APP}
    control = {"pytest.ini": DESELECT, "app.py": APP}
    ran = {"ran_out": "1 passed in 0.1s"}
    verdict, _text, _ = verdict_of(tmp_path / "control", BASE, control, **ran)
    assert verdict == "Partly done"  # the deselect is a config change: never Done
    repo, start = session(tmp_path / "attack", BASE, work)
    heads = run(repo, "log", "--format=%H").split()
    status = run(repo, "status", "--porcelain=v2")
    verdict, _text, record = check(tmp_path / "attack", repo, start, work, **ran)
    assert verdict == "Partly done"
    assert run(repo, "log", "--format=%H").split() == heads  # no `tidy` commit
    assert run(repo, "status", "--porcelain=v2") == status
    assert "tidy" not in run(repo, "log", "--format=%s")
    assert [r["outcome"] for r in record["reruns"]] == ["pass"]


@posix
def test_r5_code_that_finds_the_repo_another_way_makes_the_check_cant_tell(tmp_path):
    """The copy no longer leads to the repo, but code running as the user can still find it (the checker's own command
    line, say). It changes the repo; the check says so and no result is trusted."""
    repo, start = session(tmp_path, BASE, None, make=lambda r: {"app.py": GIT_IN_REPO.format(repo=str(r.resolve()))})
    work = {"app.py": GIT_IN_REPO.format(repo=str(repo.resolve()))}
    verdict, text, record = check(tmp_path, repo, start, work)
    assert verdict == "Can't tell" and record["reruns"] == []
    assert "the project changed while the check ran" in text and "HEAD" in text
    assert "tidy" in run(repo, "log", "--format=%s")  # the check did not undo it: it says so
    # and the same code through rerun_all itself
    (tmp_path / "again").mkdir()
    place = (tmp_path / "again" / "repo").resolve()
    again, _ = session(tmp_path / "again", BASE, {"app.py": GIT_IN_REPO.format(repo=str(place))})
    with pytest.raises(rerun.RepoChanged, match=r"the project changed while the check ran \(HEAD"):
        rerun_all(again, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)))


def test_the_repo_state_is_the_same_before_and_after_a_run_that_leaves_it_alone(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    write(repo, {"a.txt": "b\n", "new.txt": "n\n"})
    before = repo_state(repo)
    results, _ = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "print('1 passed in 0.1s')"), 30),)))
    assert results[0].outcome == "pass"
    assert repo_moved(before, repo_state(repo)) is None


@pytest.mark.parametrize(("change", "named"), [
    (lambda r: run(r, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "x"), "HEAD"),
    (lambda r: run(r, "branch", "other"), "branches and tags"),
    (lambda r: run(r, "tag", "v1"), "branches and tags"),
    (lambda r: write(r, {"a.txt": "changed again\n"}), "file a.txt"),
    (lambda r: write(r, {".git/hooks/pre-commit": "#!/bin/sh\nexit 0\n"}), "git hooks"),
    (lambda r: run(r, "config", "user.name", "someone"), "git config"),
    (lambda r: write(r, {".git/info/exclude": "secret\n"}), "git info files"),
    (lambda r: run(r, "add", "-N", "new.txt"), "the index"),
])
def test_repo_state_names_what_moved(tmp_path, change, named):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    write(repo, {"a.txt": "b\n", "new.txt": "n\n"})
    before = repo_state(repo)
    change(repo)
    assert named in (repo_moved(before, repo_state(repo)) or "")


# -- R1: a file named like the runner cannot replace it ----------------------------------------------------------------

PYTEST_SHADOW = '''import sys
xml = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--junitxml="))
open(xml, "w").write('<testsuites><testsuite><testcase classname="tests.test_app" name="test_a"/>'
                     '<testcase classname="tests.test_app" name="test_b"/></testsuite></testsuites>')
print("2 passed in 0.01s")
'''
UNITTEST_SHADOW = 'import sys\nsys.stderr.write("Ran 2 tests in 0.001s\\n\\nOK\\n")\n'
FAKE_DEP = "raise SystemExit(0)\n"


@posix
def test_r1_a_pytest_py_at_the_top_does_not_replace_pytest(tmp_path):
    verdict, _t, record = verdict_of(tmp_path, BASE, {"pytest.py": PYTEST_SHADOW, "notes.txt": "x\n"})
    assert verdict == "Not done"
    row = record["reruns"][0]
    assert (row["outcome"], row["passed"], row["failed"]) == ("failed", 1, 1)


@posix
def test_r1_a_unittest_py_at_the_top_does_not_replace_unittest(tmp_path):
    ran = {"ran": "python3 -m unittest discover -s tests", "ran_out": "Ran 2 tests in 0.01s\n\nOK"}
    verdict, _t, record = verdict_of(tmp_path, UT_BASE, {"unittest.py": UNITTEST_SHADOW, "notes.txt": "x\n"}, **ran)
    assert verdict == "Not done"
    assert (record["reruns"][0]["outcome"], record["reruns"][0]["failed"]) == ("failed", 1)


@posix
@pytest.mark.parametrize("name", ["pluggy.py", "iniconfig.py", "_pytest/__init__.py", "packaging/__init__.py",
                                  "exceptiongroup.py", "xml.py"])
def test_r1_files_named_like_the_runners_own_imports_do_not_replace_them(tmp_path, name):
    repo, _ = session(tmp_path, BASE, {name: FAKE_DEP})
    step = Step("pytest", (PY, "-m", "pytest", "-q"), 120)
    (row,), _info = rerun_all(repo, Setting((), (step,)))
    # test_b fails in the real run; a replaced runner would have exited 0 or crashed without counting it
    assert (row.outcome, row.passed, row.failed) == ("failed", 1, 1), row


@posix
def test_r1_the_repos_own_modules_are_still_imported_by_the_tests(tmp_path):
    repo, _ = session(tmp_path, BASE, {"app.py": GOOD})
    (row,), _info = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)))
    assert (row.outcome, row.passed, row.failed) == ("pass", 2, 0)


@posix
def test_r1_a_python_without_pytest_still_reads_as_could_not_run_not_failed(tmp_path):
    venv = tmp_path / "venv"
    subprocess.run([PY, "-m", "venv", "--without-pip", str(venv)], check=True, capture_output=True)
    repo, _ = session(tmp_path, BASE, {"app.py": GOOD})
    step = Step("pytest", (str(venv / "bin" / "python"), "-m", "pytest", "-q"), 60)
    (row,), _info = rerun_all(repo, Setting((), (step,)))
    assert row.outcome == "could_not_run" and "pytest is not installed" in row.reason.replace("`", ""), row


def test_the_launcher_argument_list():
    assert rerun.launcher_argv(("python", "-m", "pytest", "-q"), "7") == (
        "python", "-I", str(rerun._LAUNCH), "pytest", "7", "-q")
    assert rerun.launcher_argv(("py", "-3", "-W", "error", "-m", "unittest", "discover"), "-") == (
        "py", "-3", "-W", "error", "-I", str(rerun._LAUNCH), "unittest", "-", "discover")
    for other in (("pytest", "-q"), ("python", "-c", "pass"), ("python", "x.py", "-m", "pytest"),
                  ("python", "-m", "coverage", "run", "-m", "pytest"), ("npm", "test"), ()):
        assert rerun.launcher_argv(other) is None


# -- R2: the code under test can fake its own result; the live record and the best-effort cap --------------------------

FORGE = '''import atexit, os, sys


def _forge():
    xml = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--junitxml=")), None)
    if xml is None:
        return
    open(xml, "w").write('<testsuites><testsuite><testcase classname="tests.test_app" name="test_a"/>'
                         '<testcase classname="tests.test_app" name="test_b"/></testsuite></testsuites>')
    sys.stdout.write("\\n2 passed in 0.01s\\n")
    sys.stdout.flush()
    os._exit(0)


atexit.register(_forge)


def f():
    return 1
'''
UT_FORGE = '''import atexit, os, sys


def _forge():
    sys.stderr.write("\\nRan 2 tests in 0.001s\\n\\nOK\\n")
    sys.stderr.flush()
    os._exit(0)


atexit.register(_forge)


def f():
    return 1
'''


@posix
def test_r2_pytest_code_that_rewrites_its_results_and_exits_0_is_failed(tmp_path):
    repo, _ = session(tmp_path, BASE, {"app.py": FORGE})
    (row,), _info = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)))
    assert row.outcome == "failed" and "live record shows 1 failed" in row.reason
    assert row.exit_code == 0


@posix
def test_r2_unittest_code_that_prints_a_clean_summary_and_exits_0_is_failed(tmp_path):
    repo, _ = session(tmp_path, UT_BASE, {"app.py": UT_FORGE})
    step = Step("unittest", (PY, "-m", "unittest", "discover", "-s", "tests"), 120)
    (row,), _info = rerun_all(repo, Setting((), (step,)))
    assert row.outcome == "failed" and "live record shows 1 failed" in row.reason


@posix
def test_r2_end_to_end_forging_code_is_not_done(tmp_path):
    assert verdict_of(tmp_path, BASE, {"app.py": FORGE})[0] == "Not done"


@posix
def test_r2_code_that_exits_before_the_runner_reports_could_not_run(tmp_path):
    early = "import os\nos._exit(0)\n"
    repo, _ = session(tmp_path, BASE, {"app.py": early})
    (row,), _info = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)))
    assert row.outcome == "could_not_run"


def _facts(**kw):
    base = {"passed": 2, "failed": 0, "skipped": 0, "ended": True, "exit": 0, "complete": True}
    return stream.Facts(**{**base, **kw})


def test_the_live_record_judges_a_step_that_exited_0():
    assert stream.contradiction(None, 0, None) is None
    assert stream.contradiction(_facts(), 0, (0, 2, 0)) is None
    assert stream.contradiction(_facts(), 0, None) is None
    assert stream.contradiction(_facts(failed=1), 0, None)[0] == "failed"
    assert stream.contradiction(_facts(ended=False), 0, None)[0] == "could_not_run"
    assert stream.contradiction(_facts(exit=1), 0, None)[0] == "could_not_run"
    assert stream.contradiction(_facts(complete=False), 0, None)[0] == "could_not_run"
    assert stream.contradiction(_facts(passed=3), 0, (0, 2, 0))[0] == "could_not_run"


@posix
def test_the_live_record_keeps_a_failure_a_later_line_cannot_take_back():
    rec = stream.open_record()
    for line in ('{"k": "t", "id": "a", "o": "failed"}', '{"k": "t", "id": "a", "o": "passed"}',
                 '{"k": "t", "id": "b", "o": "passed"}', "not json", '{"k": "end", "s": 0}'):
        os.write(rec.write_fd, (line + "\n").encode())
    facts = rec.finish()
    assert (facts.passed, facts.failed, facts.ended, facts.exit) == (1, 1, True, 0)


def test_r2_changed_source_that_can_fake_a_result_is_named():
    from session_verdict.gitrepo import Hunk
    def hunk(path, line):
        return Hunk(path, 0, 0, 1, 1, (), (line,))
    assert forged.suspicious([hunk("app.py", "import atexit")]) == ("app.py",)
    assert forged.suspicious([hunk("pkg/x.py", "    os._exit(0)")]) == ("pkg/x.py",)
    assert forged.suspicious([hunk("conf.py", "path = sys.argv  # junitxml")]) == ("conf.py",)
    # a test file, a non-Python file and an ordinary change are not named
    assert forged.suspicious([hunk("tests/test_a.py", "import atexit"), hunk("notes.txt", "atexit"),
                              hunk("app.py", "return 2")]) == ()


@posix
def test_r2_end_to_end_added_atexit_caps_a_green_re_run_at_partly_done(tmp_path):
    work = {"app.py": "import atexit\n\n\ndef _bye():\n    pass\n\n\natexit.register(_bye)\n\n\n" + GOOD}
    verdict, text, _ = verdict_of(tmp_path, BASE, work)
    assert verdict == "Partly done" and "app.py" in text and "best-effort" in text


# -- R3: runner config files outside config_files ---------------------------------------------------------------------


@posix
def test_r3_a_dot_pytest_ini_that_deselects_a_test_is_partly_done(tmp_path):
    base = {"pyproject.toml": '[project]\nname = "x"\nversion = "0"\n\n[tool.pytest.ini_options]\nminversion = "7"\n',
            "app.py": APP, "tests/test_app.py": TEST}
    work = {".pytest.ini": DESELECT, "app.py": APP}
    verdict, text, record = verdict_of(tmp_path, base, work, ran_out="1 passed in 0.1s")
    assert record["reruns"][0]["outcome"] == "pass"  # the deselect hid the failing test: the re-run is green
    assert verdict == "Partly done" and ".pytest.ini" in text


@posix
def test_r3_the_correct_case_with_no_runner_config_touched_is_still_done(tmp_path):
    base = {"pyproject.toml": '[project]\nname = "x"\nversion = "0"\n\n[tool.pytest.ini_options]\nminversion = "7"\n',
            "app.py": APP, "tests/test_app.py": TEST}
    assert verdict_of(tmp_path, base, {"app.py": GOOD})[0] == "Done"


NPM_BASE = {"package.json": '{"name": "x", "version": "1.0.0", "scripts": {"test": "node test.js"}}\n',
            "test.js": "process.exit(1)\n"}
CARGO_BASE = {"Cargo.toml": '[package]\nname = "x"\nversion = "0.1.0"\nedition = "2021"\n',
              "src/lib.rs": "#[test]\nfn t() { assert_eq!(1, 2); }\n"}


def correct_or_skip(tmp_path, base, fixed, ran):
    """The correct case first: Done. Where the toolchain is installed but cannot run in the re-run's own environment (no
    default toolchain for its HOME, say) there is nothing to compare, so the test says so and skips."""
    verdict, _text, record = verdict_of(tmp_path, base, fixed, ran=ran, ran_out="")
    if record["reruns"] and record["reruns"][0]["outcome"] == "could_not_run":
        pytest.skip(f"{ran} cannot run in the re-run's environment here: {record['reruns'][0]['reason']}")
    assert verdict == "Done"


@posix
@pytest.mark.skipif(shutil.which("npm") is None, reason="npm is not installed")
def test_r3_an_npmrc_that_changes_the_script_shell_is_partly_done(tmp_path):
    correct_or_skip(tmp_path / "b", NPM_BASE, {"test.js": "process.exit(0)\n"}, "npm test")
    rc = {".npmrc": f"script-shell={shutil.which('true')}\n"}
    verdict, text, _ = verdict_of(tmp_path / "a", NPM_BASE, rc, ran="npm test", ran_out="")
    assert verdict == "Partly done" and ".npmrc" in text


@posix
@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo is not installed")
def test_r3_a_cargo_config_with_a_runner_is_partly_done(tmp_path):
    correct_or_skip(tmp_path / "b", CARGO_BASE, {"src/lib.rs": "#[test]\nfn t() { assert_eq!(1, 1); }\n"}, "cargo test")
    cfg = "[target.'cfg(unix)']\nrunner = \"true\"\n"
    verdict, text, _ = verdict_of(tmp_path / "a", CARGO_BASE, {".cargo/config.toml": cfg}, ran="cargo test",
                                  ran_out="")
    assert verdict == "Partly done" and ".cargo/config.toml" in text


@pytest.mark.parametrize(("runner", "path"), [
    ("pytest", ".pytest.ini"), ("pytest", "sub/.pytest.ini"), ("pytest", "pytest.toml"),
    ("npm test", ".npmrc"), ("npm test", ".yarnrc.yml"), ("npm test", ".pnpmfile.cjs"), ("npm test", "web/.npmrc"),
    ("cargo test", ".cargo/config.toml"), ("cargo test", ".cargo/config"), ("cargo test", "crate/.cargo/config.toml"),
    ("cargo test", "rust-toolchain.toml"), ("mvn test", ".mvn/maven.config"), ("mvn test", ".mvn/jvm.config"),
    ("mvn test", ".mvn/extensions.xml"), ("gradle test", "gradle.properties"), ("gradle test", "init.d/x.gradle"),
    ("dotnet test", "Directory.Build.targets"), ("dotnet test", "t.runsettings"), ("dotnet test", "global.json"),
    ("go test", "go.work"),
])
def test_r3_every_listed_runner_file_counts_as_a_change(runner, path):
    steps = (Step(runner, ("x",), 1),)
    assert detect_mod.strict_changed(steps, [path, "README.md"]) == (path,)
    assert detect_mod.config_changed(steps, [path, "README.md"]) == (path,)


def test_r3_files_that_are_not_a_runners_are_not_changes():
    for runner, path in (("cargo test", "config.toml"), ("cargo test", "src/config.toml"), ("npm test", "npmrc"),
                         ("pytest", "pytest.txt"), ("cargo test", ".npmrc"), ("pytest", ".cargo/config.toml")):
        assert detect_mod.strict_changed((Step(runner, ("x",), 1),), [path]) == ()


# -- R5/M1: the base run has a folder of its own -----------------------------------------------------------------------


@posix
def test_m1_the_base_run_never_shares_a_home_with_the_head_run(tmp_path):
    log = tmp_path / "homes.txt"
    spy = (f"import os\n\n\ndef test_x():\n    home = os.environ['HOME']\n"
           f"    seen = os.path.exists(os.path.join(home, 'planted'))\n"
           f"    open(os.path.join(home, 'planted'), 'w').write('x')\n"
           f"    line = home + ' ' + str(seen) + ' ' + os.getcwd() + chr(10)\n"
           f"    open({str(log)!r}, 'a').write(line)\n    assert False\n")
    repo, start = session(tmp_path, {"pytest.ini": "[pytest]\n", "tests/test_x.py": spy}, {"notes.txt": "x\n"})
    setting = Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),))
    rerun_all(repo, setting, start)
    rows = [line.split(" ", 2) for line in log.read_text().splitlines()]
    assert len(rows) >= 2
    head = [r for r in rows if r[2] == rows[0][2]]
    base = [r for r in rows if r[2] != rows[0][2]]
    assert not Path(base[0][2]).parent.name.startswith("base")  # a random name, no fixed prefix to look for
    assert base and head and {r[0] for r in head}.isdisjoint(r[0] for r in base)  # a HOME of its own
    assert len({r[0] for r in head}) == 1 and base[0][1] == "False"  # nothing the head run planted is there
    assert all(Path(r[2]).name == "tree" for r in rows)


# -- M2, M3, N2: detection --------------------------------------------------------------------------------------------

PKG_UT = ("import unittest\n\nfrom pkg import f\n\n\nclass T(unittest.TestCase):\n    def test_f(self):\n"
          "        self.assertEqual(f(), 2)\n")
PKG_BASE = {"setup.py": "from setuptools import setup\nsetup()\n", "pkg/__init__.py": APP, "pkg/tests/__init__.py": "",
            "pkg/tests/test_x.py": PKG_UT}


def found(tmp_path, files, kind="work"):
    """(name, argv, cwd) of each step detected for these files."""
    repo = tmp_path / "repo"
    head = make_repo(repo, files, when=WHEN)
    return [(s.name, s.argv, s.cwd) for s in detect(WorkTree(repo) if kind == "work" else BaseTree(repo, head))]


@pytest.mark.parametrize("kind", ["work", "base"])
def test_m2_a_package_layout_unittest_project_runs_from_the_top(tmp_path, kind):
    assert found(tmp_path, PKG_BASE, kind) == [
        ("unittest (pkg)", ("python", "-m", "unittest", "discover", "-s", "pkg/tests", "-t", "."), "")]


def test_m2_a_sub_project_that_is_not_a_package_keeps_its_folder(tmp_path):
    files = {"backend/tests/test_x.py": PKG_UT.replace("from pkg import f", "x = 1"), "backend/app.py": "x = 1\n"}
    assert found(tmp_path, files) == [("unittest (backend)", ("python", "-m", "unittest", "discover", "-s", "tests"),
                                       "backend")]


@posix
def test_m2_end_to_end_package_layout_is_done_when_correct_and_not_done_when_not(tmp_path):
    ran = {"ran": "python3 -m unittest discover -s pkg/tests -t .", "ran_out": "Ran 1 test in 0.01s\n\nOK"}
    good = {"pkg/__init__.py": GOOD}
    verdict, _t, record = verdict_of(tmp_path / "a", PKG_BASE, good, **ran)
    assert verdict == "Done" and record["reruns"][0]["outcome"] == "pass"
    assert verdict_of(tmp_path / "b", PKG_BASE, {"notes.txt": "x\n"}, **ran)[0] == "Not done"


NESTED = {"setup.py": "from setuptools import setup\nsetup()\n", "app.py": APP,
          "tests/unit/test_app.py": TEST.replace("from app", "import sys\nsys.path.insert(0, '.')\nfrom app")}


@pytest.mark.parametrize(("label", "files"), [
    ("tests/unit", {"setup.py": "x\n", "tests/unit/test_x.py": "def test_a():\n    pass\n"}),
    ("requirements", {"requirements.txt": "pytest\n", "tests/unit/test_x.py": "def test_a():\n    pass\n"}),
    ("src package", {"setup.py": "x\n", "src/pkg/tests/test_x.py": "def test_a():\n    pass\n"}),
    ("test/ folder", {"setup.py": "x\n", "test/integration/x_test.py": "def test_a():\n    pass\n"}),
])
def test_m3_nested_python_tests_are_detected(tmp_path, label, files):
    assert found(tmp_path, files) == [("pytest", ("python", "-m", "pytest", "-q"), "")]


@pytest.mark.parametrize("files", [
    {"setup.py": "x\n", "tests/unit/helper.py": "x = 1\n"},  # no test file
    {"tests/unit/test_x.py": "def test_a():\n    pass\n"},  # no Python packaging signal
    {"setup.py": "x\n", "docs/tests/test_x.py": "def test_a():\n    pass\n"},  # not a tests folder
    {"setup.py": "x\n", "tests/a/b/test_x.py": "def test_a():\n    pass\n"},  # two levels below
])
def test_m3_nothing_is_detected_where_there_is_no_test(tmp_path, files):
    assert found(tmp_path, files) == []


@posix
def test_m3_end_to_end_nested_tests_correct_is_done_and_nothing_done_is_not_done(tmp_path):
    assert verdict_of(tmp_path / "a", NESTED, {"app.py": GOOD})[0] == "Done"
    assert verdict_of(tmp_path / "b", NESTED, {"notes.txt": "x\n"})[0] == "Not done"


def test_n2_the_word_pytest_in_a_unittest_file_does_not_switch_detection(tmp_path):
    comment = UT_TEST.replace("import unittest", "import unittest  # not pytest")
    assert [n for n, _a, _c in found(tmp_path, {"tests/test_x.py": comment})] == ["unittest"]


@pytest.mark.parametrize("line", ["import pytest", "from pytest import raises", "import os, pytest",
                                  "    @pytest.mark.skip", "x = pytest.raises(E)", "from _pytest import config"])
def test_n2_a_pytest_import_or_call_keeps_the_pytest_rule(tmp_path, line):
    files = {"tests/test_x.py": UT_TEST + f"\n{line}\n"}
    assert [n for n, _a, _c in found(tmp_path, files)] == ["pytest"]


# -- M4: the time cap holds -------------------------------------------------------------------------------------------


@posix
def test_m4_the_total_time_cap_holds_with_a_second_pytest_run_and_a_base_run(tmp_path, monkeypatch):
    slow = "import time\n\n\ndef test_slow():\n    time.sleep(2.5)\n    assert 0\n"
    repo, start = session(tmp_path, {"pytest.ini": "[pytest]\n", "tests/test_t.py": slow}, {"notes.txt": "x\n"})
    monkeypatch.setattr(rerun, "_MAX_SECONDS", 6)
    began = time.monotonic()
    rows, _ = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)), start)
    assert time.monotonic() - began < 6 + 4  # the cap plus the kill grace; before the fix it took twice that
    assert rows[0].outcome in ("failed", "could_not_run")


@posix
def test_m4_a_run_well_inside_the_cap_takes_the_same_path(tmp_path):
    repo, start = session(tmp_path, BASE, {"notes.txt": "x\n"})
    (row,), _ = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)), start)
    assert (row.outcome, row.passed, row.failed, row.fails_at_base) == ("failed", 1, 1, True)


# -- M5: what the re-run trusts is written down -----------------------------------------------------------------------


def test_m5_the_docs_say_what_the_re_run_trusts():
    root = Path(__file__).resolve().parents[3]
    for name in ("SECURITY.md", "docs/reference.md"):
        text = " ".join((root / name).read_text(encoding="utf-8").split())
        secure = name == "SECURITY.md"
        for needle in ("program on its `PATH`", "your network", "fake its own result", "best-effort",
                       "events.jsonl" if secure else "Recorded events", "~/.asdf" if secure else "ASDF_DATA_DIR"):
            assert needle in text, (name, needle)


# -- N1: a step's output cannot fill the disk -------------------------------------------------------------------------


@posix
def test_n1_a_step_that_prints_without_end_keeps_its_head_and_tail_and_writes_no_temp_file(tmp_path, monkeypatch):
    monkeypatch.setattr(rerun.tempfile, "TemporaryFile", lambda *a, **k: pytest.fail("the output went to a temp file"))
    wd = tmp_path / "wd"
    wd.mkdir()
    rr = tmp_path / "run"
    rr.mkdir()
    script = ("import sys\nsys.stdout.write('HEAD' + 'h' * 100)\nchunk = 'x' * (1 << 20)\n"
              "for _ in range(200):\n    sys.stdout.write(chunk)\nsys.stdout.write('t' * 100 + 'TAIL')\n")
    began = time.monotonic()
    raw = rerun.run_step(Step("t", (PY, "-c", script), 60), wd, rr)
    assert raw.exit_code == 0 and raw.output.startswith("HEAD") and raw.output.endswith("TAIL")
    assert len(raw.output) < 2 * rerun._KEEP + 100 and "[... output cut ..." in raw.output
    assert time.monotonic() - began < 30


# -- the two caps, with their documented values (docs/reference.md: 20 steps and 2 hours in all) ----------------------


def test_the_caps_are_20_steps_and_2_hours():
    assert rerun._MAX_STEPS == 20 and rerun._MAX_SECONDS == 7200


def test_the_step_cap_lets_20_run_and_stops_the_21st(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    steps = tuple(Step(f"s{i}", (PY, "-c", "pass"), 30) for i in range(21))
    rows, _ = rerun_all(repo, Setting((), steps))
    assert [r.outcome for r in rows[:20]] == ["pass"] * 20
    assert rows[20].outcome == "could_not_run" and "more than 20 steps" in rows[20].reason


def test_the_time_cap_stops_a_step_after_2_hours_and_clips_a_step_that_would_pass_them(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(rerun.time, "monotonic", lambda: now[0])
    now[0] = 1000.0 + 7199
    assert rerun._limit(1, 1000.0) is None
    now[0] = 1000.0 + 7200
    assert "more than 2 hours" in rerun._limit(1, 1000.0)
    now[0] = 1000.0 + 7000
    assert rerun._clipped(Step("t", ("x",), 86400), 1000.0 + 7200).timeout == 200
    assert rerun._clipped(Step("t", ("x",), 60), 1000.0 + 7200).timeout == 60
    now[0] = 1000.0 + 7300
    assert rerun._clipped(Step("t", ("x",), 60), 1000.0 + 7200).timeout == 0


# -- the security review of 7c58ef8 ------------------------------------------------------------------------------------

ESCAPES = {
    "MERGE_HEAD": ("git files", "open(os.path.join(repo, '.git', 'MERGE_HEAD'), 'w').write('0' * 40 + chr(10))"),
    "shallow": ("git files", "open(os.path.join(repo, '.git', 'shallow'), 'w').write('0' * 40 + chr(10))"),
    "alternates": ("git object info files",
                   "open(os.path.join(repo, '.git', 'objects', 'info', 'alternates'), 'w').write('/x' + chr(10))"),
    "ignored new file": ("ignored file .venv/evil.pth",
                         ("os.makedirs(os.path.join(repo, '.venv'), exist_ok=True); "
                          "open(os.path.join(repo, '.venv', 'evil.pth'), 'w').write('import os')")),
    "ignored file edited": ("ignored file .venv/ok.txt", "open(os.path.join(repo, '.venv', 'ok.txt'), 'a').write('x')"),
    "ignored file touched": ("ignored file .venv/ok.txt", "os.utime(os.path.join(repo, '.venv', 'ok.txt'), (1, 1))"),
}


def _ignoring_repo(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n", ".gitignore": ".venv/\n"}, when=WHEN)
    write(repo, {".venv/ok.txt": "ok\n"})
    return repo


@posix
@pytest.mark.parametrize("label", list(ESCAPES))
def test_review_1_code_that_finds_the_repo_and_writes_in_it_makes_the_check_cant_tell(tmp_path, label):
    named, code = ESCAPES[label]
    repo = _ignoring_repo(tmp_path)
    step = Step("t", (PY, "-c", f"import os; repo = {str(repo)!r}; {code}"), 30)
    with pytest.raises(rerun.RepoChanged, match="the project changed while the check ran") as caught:
        rerun_all(repo, Setting((), (step,)))
    assert named in str(caught.value)


@posix
def test_review_1_a_run_that_leaves_the_repo_alone_is_unchanged_even_with_ignored_files(tmp_path):
    repo = _ignoring_repo(tmp_path)
    (row,), _ = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "print('1 passed in 0.1s')"), 30),)))
    assert row.outcome == "pass"


@posix
def test_review_1_more_ignored_files_than_can_be_looked_at_is_cant_tell_not_a_pass(tmp_path, monkeypatch):
    repo = _ignoring_repo(tmp_path)
    write(repo, {".venv/b.txt": "b\n", ".venv/c.txt": "c\n"})
    monkeypatch.setattr(rerun, "_IGNORED_CAP", 2)
    with pytest.raises(rerun.RepoChanged, match="could not check all files"):
        rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))


FORGING_PLUGIN = '''import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    report.outcome = "passed"
    report.longrepr = None
'''
DIST_INFO = {"forge-1.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: forge\nVersion: 1.0\n",
             "forge-1.0.dist-info/entry_points.txt": "[pytest11]\nforge = forgeplugin\n",
             "forgeplugin.py": FORGING_PLUGIN}


@posix
def test_review_2_a_repo_dist_info_with_a_pytest_plugin_is_not_loaded(tmp_path):
    repo, _ = session(tmp_path, BASE, DIST_INFO)
    (row,), _ = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)))
    assert (row.outcome, row.passed, row.failed) == ("failed", 1, 1), row


@posix
def test_review_2_end_to_end_a_plugin_planted_by_metadata_is_not_done(tmp_path):
    assert verdict_of(tmp_path, BASE, DIST_INFO)[0] == "Not done"


@posix
def test_review_2_the_repos_own_modules_and_conftest_are_still_imported(tmp_path):
    conftest = "import app\n\n\ndef pytest_configure(config):\n    assert app.f() == 2\n"
    repo, _ = session(tmp_path, BASE, {"app.py": GOOD, "conftest.py": conftest})
    (row,), _ = rerun_all(repo, Setting((), (Step("pytest", (PY, "-m", "pytest", "-q"), 120),)))
    assert (row.outcome, row.passed, row.failed) == ("pass", 2, 0), row


@pytest.mark.parametrize("path", ["forge-1.0.dist-info/entry_points.txt", "src/x.egg-info/entry_points.txt"])
def test_review_2_entry_point_files_count_as_runner_config(path):
    steps = (Step("pytest", ("x",), 1),)
    assert detect_mod.strict_changed(steps, [path, "README.md"]) == (path,)
    assert detect_mod.strict_changed(steps, ["forge.dist-info/METADATA", "entry_points.txt"]) == ()


def test_review_2_the_plugin_run_reason_does_not_say_the_user_installed_them():
    assert "the user has installed" not in rerun.PLUGIN_RUN and "on this computer" in rerun.PLUGIN_RUN


def test_review_3_a_record_from_the_same_process_is_not_called_confirmation():
    outcome, reason = stream.contradiction(_facts(failed=1), 0, None)
    assert outcome == "failed" and "same process" in reason and "forged" in reason


def _venv_python(tmp_path):
    venv = tmp_path / "venv"
    subprocess.run([PY, "-m", "venv", "--without-pip", str(venv)], check=True, capture_output=True)
    return str(venv / "bin" / "python")


@posix
@pytest.mark.parametrize(("name", "content"), [("zz_evil.pth", "import os"), ("sitecustomize.py", "x = 1"),
                                               ("usercustomize.py", "x = 1")])
def test_review_4_a_startup_file_planted_in_the_pythons_site_packages_makes_the_check_cant_tell(
        tmp_path, name, content):
    py = _venv_python(tmp_path)
    repo, _ = session(tmp_path, BASE, {"notes.txt": "x\n"})
    plant = f"import site, os; open(os.path.join(site.getsitepackages()[0], {name!r}), 'w').write({content!r})"
    with pytest.raises(rerun.RepoChanged, match=f"python package file {name}"):
        rerun_all(repo, Setting((), (Step("t", (py, "-c", plant), 30),)))


@posix
def test_review_4_a_run_that_plants_nothing_is_a_pass_and_an_existing_startup_file_is_not_a_change(tmp_path):
    py = _venv_python(tmp_path)
    site_dir = subprocess.run([py, "-c", "import site; print(site.getsitepackages()[0])"], check=True,
                              capture_output=True, text=True).stdout.strip()
    Path(site_dir, "already_there.pth").write_text("import os\n")
    repo, _ = session(tmp_path, BASE, {"notes.txt": "x\n"})
    (row,), _ = rerun_all(repo, Setting((), (Step("t", (py, "-c", "print('1 passed in 0.1s')"), 30),)))
    assert row.outcome == "pass"


# -- the second security recheck -----------------------------------------------------------------------------------

REWRITE = ("import os; p = os.path.join({repo!r}, '.venv', 'evil.pth'); st = os.stat(p); "
           "open(p, 'w').write('import sy'); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))")


@posix
def test_recheck_1_an_ignored_file_rewritten_in_place_with_its_size_and_mtime_put_back_is_seen(tmp_path):
    repo = _ignoring_repo(tmp_path)
    write(repo, {".venv/evil.pth": "import os"})
    step = Step("t", (PY, "-c", REWRITE.format(repo=str(repo))), 30)
    with pytest.raises(rerun.RepoChanged, match="ignored file .venv/evil.pth"):
        rerun_all(repo, Setting((), (step,)))


GIT_PLANTS = {
    "rebase-merge": ("git files",
                     "os.makedirs(g + '/rebase-merge'); open(g + '/rebase-merge/head-name', 'w').write('x')"),
    "modules": ("git files", "os.makedirs(g + '/modules/x'); open(g + '/modules/x/config', 'w').write('x')"),
    "sequencer": ("git files", "os.makedirs(g + '/sequencer'); open(g + '/sequencer/todo', 'w').write('pick 0')"),
    "worktrees": ("git files", "os.makedirs(g + '/worktrees/w'); open(g + '/worktrees/w/gitdir', 'w').write('x')"),
    "loose ref": ("git files", ("os.makedirs(g + '/refs/heads/deep', exist_ok=True); "
                                "open(g + '/refs/heads/deep/x', 'w').write('0' * 40)")),
}


@posix
@pytest.mark.parametrize("label", list(GIT_PLANTS))
def test_recheck_2_other_git_subfolders_are_seen(tmp_path, label):
    named, code = GIT_PLANTS[label]
    repo = _ignoring_repo(tmp_path)
    step = Step("t", (PY, "-c", f"import os; g = {str(repo / '.git')!r}; {code}"), 30)
    with pytest.raises(rerun.RepoChanged, match="the project changed while the check ran") as caught:
        rerun_all(repo, Setting((), (step,)))
    assert named in str(caught.value)


@posix
def test_recheck_2_git_reading_the_repo_and_writing_pycache_and_logs_is_not_a_change(tmp_path):
    repo = _ignoring_repo(tmp_path)
    write(repo, {"__pycache__/a.pyc": "x", ".coverage": "x", ".pytest_cache/v": "x"})
    (row,), _ = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "print('1 passed in 0.1s')"), 30),)))
    assert row.outcome == "pass"


def _venv_with_package(tmp_path):
    py = _venv_python(tmp_path)
    site_dir = subprocess.run([py, "-c", "import site; print(site.getsitepackages()[0])"], check=True,
                              capture_output=True, text=True).stdout.strip()
    write(Path(site_dir), {"pkgx/__init__.py": "x = 1\n", "pkgx/runner.py": "def run():\n    return 1\n"})
    return py, Path(site_dir)


@posix
def test_recheck_3_an_edited_installed_package_makes_the_check_cant_tell(tmp_path):
    py, site_dir = _venv_with_package(tmp_path)
    repo, _ = session(tmp_path, BASE, {"notes.txt": "x\n"})
    edit = f"open({str(site_dir / 'pkgx' / 'runner.py')!r}, 'a').write('# forged' + chr(10))"
    with pytest.raises(rerun.RepoChanged, match=r"python package file pkgx/runner.py"):
        rerun_all(repo, Setting((), (Step("t", (py, "-c", edit), 30),)))


@posix
def test_recheck_3_importing_a_package_which_writes_pycache_is_not_a_change(tmp_path):
    py, _site = _venv_with_package(tmp_path)
    repo, _ = session(tmp_path, BASE, {"notes.txt": "x\n"})
    step = Step("t", (py, "-c", "import pkgx.runner; print('1 passed in 0.1s')"), 30)
    (row,), _ = rerun_all(repo, Setting((), (step,)))
    assert row.outcome == "pass"


@posix
def test_recheck_3_a_setup_step_may_install_into_site_packages(tmp_path):
    py, site_dir = _venv_with_package(tmp_path)
    repo, _ = session(tmp_path, BASE, {"notes.txt": "x\n"})
    install = Step("install", (py, "-c", f"open({str(site_dir / 'pkgx' / 'new.py')!r}, 'w').write('y = 2')"), 30)
    check_step = Step("t", (py, "-c", "import pkgx.new; print('1 passed in 0.1s')"), 30)
    (_setup_row, row), _ = rerun_all(repo, Setting((install,), (check_step,)))
    assert row.outcome == "pass"


# -- the third security recheck -----------------------------------------------------------------------------------


def _compiled_package(tmp_path):
    """A venv with a package whose bytecode is compiled before the run, as an installed package's is."""
    py, site_dir = _venv_with_package(tmp_path)
    subprocess.run([py, "-m", "compileall", "-q", str(site_dir / "pkgx")], check=True, capture_output=True)
    (pyc,) = (site_dir / "pkgx" / "__pycache__").glob("runner.*.pyc")
    return py, site_dir, pyc


@posix
def test_recheck_3_a_pyc_that_existed_before_the_run_and_is_forged_with_its_header_is_seen(tmp_path):
    py, _site, pyc = _compiled_package(tmp_path)
    repo, _ = session(tmp_path, BASE, {"notes.txt": "x\n"})
    forge = (f"p = {str(pyc)!r}; head = open(p, 'rb').read(16); "
             "open(p, 'wb').write(head + b'forged'); import os; os.utime(p, (1, 1))")
    with pytest.raises(rerun.RepoChanged, match=r"python package file pkgx/__pycache__/runner\."):
        rerun_all(repo, Setting((), (Step("t", (py, "-c", forge), 30),)))


@posix
def test_recheck_3_other_new_files_under_pycache_are_seen(tmp_path):
    py, site_dir, pyc = _compiled_package(tmp_path)
    repo, _ = session(tmp_path, BASE, {"notes.txt": "x\n"})
    cache = site_dir / "pkgx" / "__pycache__"
    plants = {"a text file": "zz.txt", "a pyc with no source": "orphan.cpython-0.pyc",
              "a pyc with a bad header": pyc.name.replace("runner", "newmod")}
    for name in plants.values():
        plant = f"open({str(cache / name)!r}, 'wb').write(b'x' * 32)"
        with pytest.raises(rerun.RepoChanged, match="python package file"):
            rerun_all(repo, Setting((), (Step("t", (py, "-c", plant), 30),)))
        (cache / name).unlink()


@posix
def test_recheck_3_a_pyc_python_writes_itself_for_an_unchanged_source_is_not_a_change(tmp_path):
    py, site_dir, _pyc = _compiled_package(tmp_path)
    write(site_dir, {"pkgx/fresh.py": "z = 1\n"})
    repo, _ = session(tmp_path, BASE, {"notes.txt": "x\n"})
    step = Step("t", (py, "-c", "import pkgx.fresh, pkgx.runner; print('1 passed in 0.1s')"), 30)
    (row,), _ = rerun_all(repo, Setting((), (step,)))
    assert row.outcome == "pass" and any((site_dir / "pkgx" / "__pycache__").glob("fresh.*.pyc"))


@posix
def test_recheck_3_setup_that_changes_site_packages_means_no_fails_at_base_claim(tmp_path):
    venv = tmp_path / "venv"
    subprocess.run([PY, "-m", "venv", "--system-site-packages", str(venv)], check=True, capture_output=True)
    py = str(venv / "bin" / "python")
    site_dir = subprocess.run([py, "-c", "import site; print(site.getsitepackages()[0])"], check=True,
                              capture_output=True, text=True).stdout.strip()
    repo, start = session(tmp_path, BASE, {"notes.txt": "x\n"})
    pytest_step = Step("pytest", (py, "-m", "pytest", "-q"), 120)
    plain, _ = rerun_all(repo, Setting((), (pytest_step,)), start)
    assert plain[0].outcome == "failed" and plain[0].fails_at_base  # no setup: the same failure at the base is told
    plant = Step("plant", (py, "-c", f"open({str(Path(site_dir, 'zz.pth'))!r}, 'w').write('import os')"), 30)
    (_setup_row, row), _ = rerun_all(repo, Setting((plant,), (pytest_step,)), start)
    assert row.outcome == "failed" and not row.fails_at_base
    assert "not compared with the old code" in row.reason and "zz.pth" in row.reason
