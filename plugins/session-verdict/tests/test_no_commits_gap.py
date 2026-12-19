"""A repo with no commits: the first "What I could not see" line says the check may be running in the wrong folder, names
that folder, and says to run it from the project's repository with --base <branch or commit>."""
import subprocess

from session_verdict.cli import main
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



def test_a_folder_in_no_git_repo_is_refused_before_anything_is_written(tmp_path, monkeypatch, capsys):
    plain = tmp_path / "home"
    plain.mkdir()
    state = tmp_path / "state"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    assert main(["check", "--repo", str(plain)]) != 0
    err = capsys.readouterr().err
    assert f"{plain} is not a git repository" in err and "Nothing was written" in err
    assert not state.exists()
