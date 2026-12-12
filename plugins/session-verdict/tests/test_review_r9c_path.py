"""Review R9c point 5: a PATH entry that lies inside the judged repo is never used to find git or to run a re-run step."""
import os

import pytest
from gitfix import make_repo
from test_review_b_base import isolated  # noqa: F401

from session_verdict import gitrepo, rerun
from session_verdict.gitrepo import git, require_git
from session_verdict.rerun import rerun_all, run_step
from session_verdict.setting import Setting, Step

USR_BIN, BIN = os.path.abspath("/usr/bin"), os.path.abspath("/bin")  # absolute entries on any platform
T1 = "2026-12-01T09:00:00Z"
FORMS = ["repo_bin", "repo_venv_bin", "dotdot", "symlinked_dir", "git_dir"]


def shim(path, marker):
    """Write an executable script at path that records its run in marker and fails."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    path.chmod(0o755)


def entry_for(form, tmp_path, repo):
    """The PATH entry of one form, the folder it names inside the repo (made when missing), and its text."""
    inner = {"repo_bin": repo / "bin", "repo_venv_bin": repo / ".venv" / "bin", "dotdot": repo / "bin",
             "symlinked_dir": repo / "bin", "git_dir": repo / ".git" / "tools"}[form]
    inner.mkdir(parents=True, exist_ok=True)
    if form == "dotdot":
        if os.name == "nt":  # a drive path cannot follow "/usr/bin/../.."; climb out of the repo and back in
            return inner, os.path.join(str(repo), "..", repo.name, "bin")
        return inner, "/usr/bin/../.." + str(inner)
    if form == "symlinked_dir":
        link = tmp_path / "linked"
        link.symlink_to(inner, target_is_directory=True)
        return inner, str(link)
    return inner, str(inner)


@pytest.fixture
def fresh(monkeypatch):
    """Empty the caches that remember a git lookup, a PATH filter and a version."""
    monkeypatch.setattr(gitrepo, "_EXE", {})
    monkeypatch.setattr(gitrepo, "_GIT_VERSION", [])


@pytest.mark.parametrize("form", FORMS)
def test_a_git_file_in_a_path_entry_inside_the_repo_is_never_run(tmp_path, monkeypatch, fresh, form):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    inner, entry = entry_for(form, tmp_path, repo)
    shim(inner / "git", marker)
    monkeypatch.setenv("PATH", entry + os.pathsep + os.environ["PATH"])
    assert git(repo, "rev-parse", "--is-inside-work-tree").strip() == "true"
    assert not marker.exists()


@pytest.mark.parametrize("form", FORMS)
def test_the_version_probe_never_runs_a_git_file_inside_the_repo(tmp_path, monkeypatch, fresh, form):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    inner, entry = entry_for(form, tmp_path, repo)
    shim(inner / "git", marker)
    monkeypatch.setenv("PATH", entry + os.pathsep + os.environ["PATH"])
    require_git(repo)
    assert not marker.exists()


def test_a_git_that_resolves_into_the_repo_is_skipped_for_the_next_one(tmp_path, monkeypatch, fresh):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    shim(repo / "bin" / "git", marker)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "git").symlink_to(repo / "bin" / "git")
    monkeypatch.setenv("PATH", str(outside) + os.pathsep + os.environ["PATH"])
    assert not gitrepo._inside(os.path.realpath(outside), gitrepo._roots(repo))
    assert git(repo, "rev-parse", "--is-inside-work-tree").strip() == "true"
    assert os.path.realpath(gitrepo.git_exe(repo)) != os.path.realpath(repo / "bin" / "git") and not marker.exists()


def test_the_filtered_path_is_kept_per_repo_and_per_path_value(tmp_path, monkeypatch, fresh):
    one, two = tmp_path / "one", tmp_path / "two"
    for repo in (one, two):
        make_repo(repo, {"a.txt": "a\n"}, when=T1)
        (repo / "bin").mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join([str(one / "bin"), str(two / "bin"), USR_BIN]))
    assert gitrepo.absolute_path(one) == str(two / "bin") + os.pathsep + USR_BIN
    assert gitrepo.absolute_path(two) == str(one / "bin") + os.pathsep + USR_BIN
    assert gitrepo.absolute_path() == os.environ["PATH"]


@pytest.mark.parametrize("form", FORMS)
def test_the_rerun_env_drops_a_path_entry_inside_the_repo(tmp_path, monkeypatch, fresh, form):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    _, entry = entry_for(form, tmp_path, repo)
    monkeypatch.setenv("PATH", os.pathsep.join([entry, USR_BIN, BIN]))
    run_root = tmp_path / "run"
    run_root.mkdir()
    assert rerun._env(run_root, repo)["PATH"] == USR_BIN + os.pathsep + BIN


@pytest.mark.parametrize("form", FORMS)
def test_a_rerun_step_found_only_in_a_path_entry_inside_the_repo_is_not_run(tmp_path, monkeypatch, fresh, form):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    inner, entry = entry_for(form, tmp_path, repo)
    shim(inner / "mytool", marker)
    monkeypatch.setenv("PATH", entry + os.pathsep + os.environ["PATH"])
    results, _ = rerun_all(repo, Setting((), (Step("mytool", ("mytool",), 30),)))
    assert not marker.exists()
    assert results[0].outcome != "pass", results[0]


def test_a_rerun_step_still_finds_a_tool_outside_the_repo(tmp_path, monkeypatch, fresh):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    run_root = tmp_path / "run"
    run_root.mkdir()
    work = tmp_path / "wd"
    work.mkdir()
    raw = run_step(Step("sh", ("sh", "-c", "echo seven"), 30), work, run_root, repo)
    assert raw.exit_code == 0 and "seven" in raw.output


def test_the_rerun_path_is_checked_again_on_every_call(tmp_path, monkeypatch, fresh):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    (repo / "bin").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "tools"
    link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("PATH", os.pathsep.join([str(link), USR_BIN]))
    run_root = tmp_path / "run"
    run_root.mkdir()
    assert str(link) in rerun._env(run_root, repo)["PATH"].split(os.pathsep)
    link.unlink()
    link.symlink_to(repo / "bin", target_is_directory=True)
    assert str(link) not in rerun._env(run_root, repo)["PATH"].split(os.pathsep)
