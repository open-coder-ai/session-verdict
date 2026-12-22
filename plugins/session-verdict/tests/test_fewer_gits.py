"""SV-FEWER-GITS: a read named by a full object id is asked once in a check; every read that can change is asked again."""
import json
import sys

import pytest
from e2e import FIXED, WHEN, scenario
from gitfix import commit_all, make_repo, run, sha, write

from session_verdict import gitrepo

LATER = "2026-12-01T11:00:00Z"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.fixture
def started(monkeypatch):
    """The words of every git process the checker starts, without the program."""
    words = []
    real = gitrepo._run

    def counting(argv, cwd, env, timeout=None):
        words.append(tuple(argv[1:]))
        return real(argv, cwd, env, timeout)

    monkeypatch.setattr(gitrepo, "_run", counting)
    return words


def asked(started, sub):
    return sum(1 for words in started if sub in words)


def test_a_tree_and_its_id_are_asked_once_inside_a_check_and_every_time_outside(tmp_path, started):
    repo = tmp_path / "repo"
    head = make_repo(repo, {"a.py": "1\n", "sub/b.py": "2\n"}, when=WHEN)
    with gitrepo.read_cache():
        first = [gitrepo.list_tree(repo, head), gitrepo.list_tree(repo, head, "sub"), gitrepo.tree_of(repo, head)]
        again = [gitrepo.list_tree(repo, head), gitrepo.list_tree(repo, head, "sub"), gitrepo.tree_of(repo, head)]
    assert first == again
    assert (asked(started, "ls-tree"), asked(started, "rev-parse")) == (2, 1)
    gitrepo.list_tree(repo, head)
    with gitrepo.read_cache():
        gitrepo.list_tree(repo, head)
    assert asked(started, "ls-tree") == 4  # nothing is kept from one check to the next


@pytest.mark.parametrize("name", ["main", "HEAD", "short", "a" * 64, "UPPER"])
def test_a_name_that_is_not_a_full_id_is_asked_every_time(tmp_path, started, name):
    repo = tmp_path / "repo"
    head = make_repo(repo, {"a.py": "1\n"}, when=WHEN)
    rev = {"short": head[:12], "UPPER": head.upper()}.get(name, name)
    if len(rev) == 64:
        run(repo, "branch", rev)  # 64 digits in a sha1 repo can only be a ref's name, and a ref can move
    with gitrepo.read_cache():
        assert gitrepo.list_tree(repo, rev) == {"a.py": "100644"}
        assert gitrepo.list_tree(repo, rev) == {"a.py": "100644"}
    assert asked(started, "ls-tree") == 2


def test_a_commit_made_during_a_check_is_seen_by_the_reads_of_head(tmp_path):
    repo = tmp_path / "repo"
    head = make_repo(repo, {"a.py": "1\n"}, when=WHEN)
    with gitrepo.read_cache():
        before = (gitrepo.repo_facts(repo).head, gitrepo.list_tree(repo, "HEAD"), gitrepo.list_tree(repo, "HEAD", "sub"),
                  gitrepo.hunks_since(repo, head))
        write(repo, {"sub/b.py": "2\n"})
        moved = commit_all(repo, "during the check", LATER)
        assert before == (head, {"a.py": "100644"}, None, [])
        assert gitrepo.repo_facts(repo).head == moved
        assert gitrepo.list_tree(repo, "HEAD", "sub") == {"b.py": "100644"}  # a folder that was absent and appears
        assert [h.path for h in gitrepo.hunks_since(repo, head)] == ["sub/b.py"]


def test_a_file_another_process_changes_during_a_check_is_seen(tmp_path):
    repo = tmp_path / "repo"
    head = make_repo(repo, {"a.py": "1\n"}, when=WHEN)
    with gitrepo.read_cache():
        assert gitrepo.hunks_since(repo, head) == []
        write(repo, {"a.py": "2\n"})
        assert [h.path for h in gitrepo.hunks_since(repo, head)] == ["a.py"]
        write(repo, {"new.py": "3\n"})
        assert [h.path for h in gitrepo.hunks_since(repo, head)] == ["a.py", "new.py"]


def test_a_read_that_failed_is_asked_again_and_two_repos_are_not_mixed_up(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    make_repo(one, {"a.py": "1\n"}, when=WHEN)
    make_repo(two, {"b.py": "2\n"}, when=WHEN)
    head = sha(one)
    with gitrepo.read_cache():
        assert gitrepo.list_tree(one, head) == {"a.py": "100644"}
        assert gitrepo.list_tree(two, head) is None  # the same id, asked in a repo that lacks it
        run(two, "fetch", "-q", str(one), "main")
        assert gitrepo.list_tree(two, head) == {"a.py": "100644"}  # and it has arrived


def test_the_config_guard_runs_before_a_kept_answer(tmp_path):
    repo = tmp_path / "repo"
    head = make_repo(repo, {"a.py": "1\n"}, when=WHEN)
    with gitrepo.read_cache():
        assert gitrepo.list_tree(repo, head)
        with open(repo / ".git" / "config", "a", encoding="utf-8") as config:
            config.write('[filter "x"]\n\tclean = touch planted\n')
        with pytest.raises(gitrepo.UnsafeRepoConfig):
            gitrepo.list_tree(repo, head)


@pytest.mark.parametrize("command", [["commit", "-q", "--allow-empty", "-m", "by the re-run"],
                                     ["checkout", "-q", "--detach", "HEAD~1"]], ids=["commit", "head-moved"])
def test_a_commit_or_a_moved_head_from_the_re_run_is_seen(tmp_path, command):
    git = ["git", "-C", str(tmp_path / "repo"), "-c", "user.name=x", "-c", "user.email=x@example.invalid", *command]
    code = f"import subprocess; subprocess.run({git!r}, check=True)"
    base = {"app.py": "def f():\n    return 1\n",
            ".session-verdict.json": json.dumps({"schema": 1, "commands": {"test": [sys.executable, "-c", code]}})}
    record = scenario(tmp_path, {"app.py": FIXED["app.py"]}, [], "All tests pass.", base=base)
    assert "the project changed while the check ran" in json.dumps(record)


def test_one_check_without_a_re_run_starts_no_more_git_than_this(tmp_path, started, monkeypatch):
    import e2e

    real = e2e.main
    monkeypatch.setattr(e2e, "main", lambda argv: real([word for word in argv if word != "--rerun"]))
    scenario(tmp_path, FIXED, [("bash", "python3 -m pytest -q", "2 passed in 0.10s")], "All tests pass.")
    assert len(started) <= 48  # 79 before reads by id were kept


def test_in_a_sha256_repo_only_64_digits_are_a_full_id(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    run(repo, "init", "-q", "-b", "main", "--object-format=sha256")
    write(repo, {"a.py": "1\n"})
    head = commit_all(repo, "initial", WHEN)
    assert len(head) == 64
    assert gitrepo._fixed_read(repo, ("ls-tree", "-z", head))
    assert not gitrepo._fixed_read(repo, ("ls-tree", "-z", head[:40]))
