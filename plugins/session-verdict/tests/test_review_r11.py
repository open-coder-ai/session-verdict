"""Review R11 item 2: code from the judged repo (a symlink, a linked worktree, a parent folder) is never run by the judge or a re-run step."""
import os

import pytest
from gitfix import make_repo, run
from test_review_b_base import isolated  # noqa: F401
from test_review_r10 import fake_git, fresh  # noqa: F401

from session_verdict import gitrepo
from session_verdict.rerun import rerun_all
from session_verdict.setting import Setting, Step

pytestmark = pytest.mark.usefixtures("fresh")
T1 = "2026-12-01T09:00:00Z"


def with_path(monkeypatch, *entries):
    """Put entries ahead of the real PATH."""
    monkeypatch.setenv("PATH", os.pathsep.join([*map(str, entries), os.environ["PATH"]]))


@pytest.mark.parametrize("word", ["git", "true", "sh"])
def test_a_step_command_that_is_a_link_into_the_repo_from_a_folder_outside_it_is_not_run(tmp_path, monkeypatch, word):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    fake_git(repo / "tools" / "mine", marker)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / word).symlink_to(repo / "tools" / "mine")
    with_path(monkeypatch, outside)
    argv = (word, "-c", "true") if word == "sh" else (word, "--version") if word == "git" else (word,)
    results, _ = rerun_all(repo, Setting((), (Step("t", argv, 30),)))
    assert not marker.exists(), results


def test_the_step_path_drops_a_folder_holding_a_link_into_the_repo_and_keeps_a_clean_one(tmp_path, monkeypatch):
    from session_verdict import rerun
    repo, clean, linked = tmp_path / "repo", tmp_path / "clean", tmp_path / "linked"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    for d in (clean, linked):
        d.mkdir()
    (linked / "tool").symlink_to(repo / "a.txt")
    (clean / "tool").write_text("x", encoding="utf-8")
    run_root = tmp_path / "run"
    run_root.mkdir()
    with_path(monkeypatch, linked, clean)
    parts = rerun._env(run_root, repo)["PATH"].split(os.pathsep)
    assert str(linked) not in parts and str(clean) in parts


def linked_worktree(tmp_path):
    """A repo and a linked worktree of it; return (repo, worktree)."""
    repo, wt = tmp_path / "repo", tmp_path / "wt"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    run(repo, "worktree", "add", "-q", str(wt), "-b", "side", when=T1)
    return repo, wt


@pytest.mark.parametrize("judged", ["main", "linked"])
def test_a_path_entry_in_a_linked_worktree_of_the_same_repo_is_never_run(tmp_path, monkeypatch, judged):
    repo, wt = linked_worktree(tmp_path)
    here, other = (repo, wt) if judged == "main" else (wt, repo)
    marker = tmp_path / "ran"
    fake_git(other / "bin" / "git", marker)
    with_path(monkeypatch, other / "bin")
    gitrepo.git(here, "rev-parse", "HEAD")
    rerun_all(here, Setting((), (Step("t", ("true",), 30),)))
    assert not marker.exists()


def test_a_path_entry_that_is_a_parent_folder_of_the_repo_is_never_run(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    fake_git(tmp_path / "git", marker)
    with_path(monkeypatch, tmp_path)
    gitrepo.git(repo, "rev-parse", "HEAD")
    rerun_all(repo, Setting((), (Step("t", ("true",), 30),)))
    assert not marker.exists()


def test_the_common_dir_and_every_listed_worktree_are_protected_roots(tmp_path):
    repo, wt = linked_worktree(tmp_path)
    for judged in (repo, wt):
        roots = gitrepo._roots(judged)
        assert os.path.realpath(wt) in roots and os.path.realpath(repo) in roots
        assert os.path.realpath(repo / ".git") in roots


def test_honest_guard_a_clean_folder_and_a_sibling_of_the_repo_stay_on_the_path(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    (tmp_path / "tools").mkdir()
    with_path(monkeypatch, tmp_path / "tools")
    assert str(tmp_path / "tools") in gitrepo.absolute_path(repo).split(os.pathsep)
