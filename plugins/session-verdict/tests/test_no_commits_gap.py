"""A repo with no commits: the first "What I could not see" line says the check may be running in the wrong folder, names
that folder, and says to run it from the project's repository with --base <branch or commit>."""
import subprocess

import pytest

from session_verdict.gitrepo import BaseInfo, repo_facts
from session_verdict.verdict import _repo_gaps


def test_a_repo_with_no_commits_names_the_folder_and_says_the_check_may_be_in_the_wrong_folder(tmp_path):
    repo = tmp_path / "scratch"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    facts = repo_facts(repo)
    assert facts.is_repo and not facts.has_commits and facts.folder == str(repo)
    first = _repo_gaps(facts, BaseInfo(None, None, ()), False, None, None)[0]
    assert first.code == "repo_problem"
    assert "wrong folder" in first.text
    assert f"`{repo}`" in first.text
    assert "Run it from the project's repository with `--base <branch or commit>`." in first.text


def test_a_repo_with_commits_gets_no_such_line(tmp_path):
    repo = tmp_path / "work"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit",
                    "-q", "--allow-empty", "-m", "first"], check=True)
    facts = repo_facts(repo)
    assert facts.has_commits
    assert not [g for g in _repo_gaps(facts, BaseInfo(None, None, ()), False, None, None) if "wrong folder" in g.text]


def _home_repo(tmp_path, monkeypatch):
    """A fake home folder that is itself a git repo with no commits, and HOME pointed at it."""
    home = tmp_path / "home"
    home.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master", str(home)], check=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def test_a_home_folder_that_is_a_repo_gets_the_home_line_first(tmp_path, monkeypatch):
    home = _home_repo(tmp_path, monkeypatch)
    facts = repo_facts(home)
    gaps = _repo_gaps(facts, BaseInfo(None, None, ()), False, None, None)
    assert "is itself a git repository" in gaps[0].text and "XDG_STATE_HOME" in gaps[0].text
    assert "your whole home folder" in gaps[0].text
    assert any("is your home folder" in g.text for g in gaps)  # the no-commit line says so too


def test_the_refusal_inside_a_home_repo_names_the_home_folder(tmp_path, monkeypatch):
    from session_verdict.cli import UsageError, _refuse_inside_repo

    home = _home_repo(tmp_path, monkeypatch)
    with pytest.raises(UsageError) as info:
        _refuse_inside_repo(home / "AppData" / "Local" / "session-verdict" / "x", home)
    assert "is itself a git repository" in str(info.value) and "XDG_STATE_HOME" in str(info.value)


def test_a_normal_repo_gets_no_home_line(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    gaps = _repo_gaps(repo_facts(work), BaseInfo(None, None, ()), False, None, None)
    assert not [g for g in gaps if "itself a git repository" in g.text or "home folder" in g.text]
