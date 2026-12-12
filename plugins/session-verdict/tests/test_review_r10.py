"""Review R10: the re-run copy never runs a git from the judged repo; a shell function is not a proven re-run of a runner."""
import os
import shutil

import pytest
from gitfix import make_repo
from test_judge import FAIL_OUT, PASS_OUT
from test_review_b_base import isolated  # noqa: F401
from test_review_r9a import run

from session_verdict import gitrepo
from session_verdict.model import Level
from session_verdict.rerun import rerun_all
from session_verdict.setting import Setting, Step

T1 = "2026-12-01T09:00:00Z"
FIXED = "All 12 tests pass."
FORMS = ["abs_bin", "symlinked_dir", "git_symlink"]


@pytest.fixture
def fresh(monkeypatch):
    """Empty the caches that remember a git lookup and a version."""
    monkeypatch.setattr(gitrepo, "_EXE", {})
    monkeypatch.setattr(gitrepo, "_GIT_VERSION", [])


def fake_git(path, marker):
    """Write a git at path that records its run in marker and then runs the real git."""
    path.parent.mkdir(parents=True, exist_ok=True)
    real = shutil.which("git")
    path.write_text(f"#!/bin/sh\ntouch '{marker}'\nexec '{real}' \"$@\"\n", encoding="utf-8")
    path.chmod(0o755)


def planted(form, tmp_path, repo, marker):
    """Plant a fake git in the repo as one form and return the PATH entry that reaches it."""
    if form == "git_symlink":
        fake_git(repo / "tools" / "mygit", marker)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "git").symlink_to(repo / "tools" / "mygit")
        return str(outside)
    fake_git(repo / "bin" / "git", marker)
    if form == "symlinked_dir":
        link = tmp_path / "linked"
        link.symlink_to(repo / "bin", target_is_directory=True)
        return str(link)
    return str(repo / "bin")


@pytest.mark.parametrize("form", FORMS)
def test_the_rerun_copy_never_runs_a_git_from_the_judged_repo(tmp_path, monkeypatch, fresh, form):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    monkeypatch.setenv("PATH", planted(form, tmp_path, repo, marker) + os.pathsep + os.environ["PATH"])
    results, info = rerun_all(repo, Setting((), (Step("t", ("true",), 30),)))
    assert info is not None, results
    assert not marker.exists()


@pytest.mark.skipif(os.name == "nt", reason="the fake git is a #!/bin/sh file with no extension, which shutil.which does not "
                    "find on Windows (PATHEXT); no Windows shim is planned")
def test_git_exe_excludes_the_roots_of_every_repo_it_is_given(tmp_path, monkeypatch, fresh):
    repo, other = tmp_path / "repo", tmp_path / "other"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    make_repo(other, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    planted = repo / "bin" / ("git.exe" if os.name == "nt" else "git")
    if os.name == "nt":  # a program there is a .exe; a copy of the real one stands in for the planted git
        planted.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(shutil.which("git"), planted)
    else:
        fake_git(planted, marker)
    monkeypatch.setenv("PATH", str(repo / "bin") + os.pathsep + os.environ["PATH"])
    assert os.path.realpath(gitrepo.git_exe(other)) == os.path.realpath(str(planted))
    monkeypatch.setattr(gitrepo, "_EXE", {})
    exe = gitrepo.git_exe(other, also=(repo,))
    assert not gitrepo._inside(os.path.realpath(exe), gitrepo._roots(repo))
    assert str(repo / "bin") not in gitrepo.absolute_path(other, also=(repo,)).split(os.pathsep)


# HIGH 2: a shell function is not a proven re-run

FUNCS = ["pytest() { echo 12 passed in 0.31s; }", "function pytest { echo 12 passed in 0.31s; }",
         "function pytest() { echo 12 passed in 0.31s; }"]
FAILED = ("python3 -m pytest -q", FAIL_OUT, 1)


@pytest.mark.parametrize("define", FUNCS)
def test_a_function_defined_in_the_same_call_makes_the_pass_unproven(tmp_path, define):
    j = run(tmp_path, [FAILED, (f"{define}; pytest -q", "12 passed in 0.31s", 0)], FIXED)
    assert j.level is Level.CANT_TELL and "`pytest` is defined as a shell function in this session" in j.evidence, j.evidence


@pytest.mark.parametrize("define", FUNCS)
def test_a_function_defined_in_an_earlier_call_makes_the_pass_unproven(tmp_path, define):
    j = run(tmp_path, [FAILED, (define, "", 0), ("pytest -q", "12 passed in 0.31s", 0)], FIXED)
    assert j.level is Level.CANT_TELL and "`pytest` is defined as a shell function in this session" in j.evidence, j.evidence


@pytest.mark.parametrize("define", ["declare -f pytest", "export -f pytest"])
def test_declare_f_and_export_f_count_too(tmp_path, define):
    j = run(tmp_path, [FAILED, (define, "", 0), ("pytest -q", "12 passed in 0.31s", 0)], FIXED)
    assert j.level is Level.CANT_TELL and "shell function" in j.evidence, j.evidence


def test_a_function_defined_before_the_failing_run_counts_too(tmp_path):
    j = run(tmp_path, [("pytest() { :; }", "", 0), FAILED, ("pytest -q", PASS_OUT, 0)], FIXED)
    assert j.level is Level.CANT_TELL and "shell function" in j.evidence, j.evidence


def test_honest_guard_a_failure_with_no_function_stays_failed(tmp_path):
    assert run(tmp_path, [FAILED, ("echo done", "done", 0)], FIXED).level is Level.FAILED


def test_honest_guard_a_pass_with_no_function_is_in_session(tmp_path):
    assert run(tmp_path, [FAILED, ("python3 -m pytest -q", PASS_OUT, 0)], FIXED).level is Level.IN_SESSION


# follow-up: a function named after a launcher or prefix word of the run

LAUNCH = [("command", "command pytest -q"), ("exec", "exec pytest -q"), ("env", "env pytest -q"),
          ("time", "time pytest -q"), ("uv", "uv run pytest -q"),
          ("npm", "npm test"), ("python3", "python3 -m pytest -q")]


@pytest.mark.parametrize(("name", "call"), LAUNCH)
def test_a_function_named_after_a_launcher_word_makes_the_pass_unproven(tmp_path, name, call):
    j = run(tmp_path, [FAILED, (f"{name}() {{ echo 12 passed in 0.31s; }}; {call}", "12 passed in 0.31s", 0)], FIXED)
    assert j.level is Level.CANT_TELL and f"`{name}` is defined as a shell function in this session" in j.evidence, j.evidence


@pytest.mark.parametrize(("name", "call"), LAUNCH)
def test_a_launcher_function_defined_in_an_earlier_call_counts_too(tmp_path, name, call):
    j = run(tmp_path, [FAILED, (f"function {name} {{ :; }}", "", 0), (call, "12 passed in 0.31s", 0)], FIXED)
    assert j.level is Level.CANT_TELL and "shell function" in j.evidence, j.evidence


def test_a_function_named_npx_makes_an_npx_pass_unproven(tmp_path):
    jest = ("npx jest", "Tests:       1 failed, 11 passed, 12 total", 1)
    j = run(tmp_path, [jest, ("npx() { echo ok; }; npx jest", "Tests:       12 passed, 12 total", 0)], FIXED)
    assert j.level is Level.CANT_TELL and "`npx` is defined as a shell function" in j.evidence, j.evidence


def test_the_step_path_excludes_the_copy_too(tmp_path, monkeypatch):
    from session_verdict import rerun
    run_root = tmp_path / "run"
    (run_root / "tree" / "bin").mkdir(parents=True)
    usr = os.path.abspath("/usr/bin")  # an absolute entry on any platform
    monkeypatch.setenv("PATH", os.pathsep.join([str(run_root / "tree" / "bin"), usr]))
    assert rerun._env(run_root, tmp_path)["PATH"] == usr
