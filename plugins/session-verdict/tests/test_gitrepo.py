"""Tests for the git helpers: repo facts, the base, the reflog, uncommitted work and hunks."""

import contextlib
import errno
import os

import pytest
from gitfix import commit_all, fetched, make_repo, run, write

from session_verdict import gitrepo
from session_verdict.gitrepo import (
    BaseInfo,
    GitError,
    Hunk,
    changed_paths,
    commit_time,
    commits_after,
    epoch,
    gitlinks,
    head_at,
    head_tree_at,
    hunks_since,
    is_ignored,
    normalize_commit_time,
    repo_facts,
    resolve_base,
    show_file,
    tree_of,
    uncommitted,
)

T1 = "2026-12-01T09:00:00Z"
T2 = "2026-12-02T09:00:00Z"
T3 = "2026-12-03T09:00:00Z"
T4 = "2026-12-04T09:00:00Z"


@pytest.fixture
def spawned(monkeypatch):
    """Record every argv git() hands to the process runner."""
    calls = []
    real = gitrepo._run

    def spy(argv, *args, **kwargs):
        calls.append(list(argv))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(gitrepo, "_run", spy)
    return calls


def clone(tmp_path, when):
    """A remote repo with one commit and a clone of it made at when; return (clone path, remote head)."""
    remote = tmp_path / "remote"
    head = make_repo(remote, {"a.txt": "a\n"}, when=T1)
    run(tmp_path, "clone", "-q", str(remote), "work", when=when)
    return tmp_path / "work", head


def test_not_a_repo_and_no_commits_and_detached(tmp_path):
    facts = repo_facts(tmp_path)
    assert facts.is_repo is False and facts.has_commits is False and facts.head is None
    assert "not a git repository" in facts.problems[0]

    empty = tmp_path / "empty"
    empty.mkdir()
    run(empty, "init", "-q", "-b", "main")
    facts = repo_facts(empty)
    assert facts.is_repo is True and facts.has_commits is False and facts.branch == "main"
    assert facts.head is None and facts.tree is None and "no commits" in facts.problems[0]

    detached = tmp_path / "detached"
    head = make_repo(detached, {"a.txt": "a\n"}, when=T1)
    run(detached, "checkout", "-q", "--detach")
    facts = repo_facts(detached)
    assert facts.branch is None and "detached HEAD" in facts.problems[0]
    assert facts.head == head and facts.tree == tree_of(detached, "HEAD")


def test_repo_on_a_branch_has_no_problems(tmp_path):
    head = make_repo(tmp_path / "r", {"a.txt": "a\n"}, when=T1)
    facts = repo_facts(tmp_path / "r")
    assert (facts.is_repo, facts.has_commits, facts.branch, facts.head, facts.tree, facts.problems) == (
        True, True, "main", head, tree_of(tmp_path / "r", head), ())


def test_base_is_never_fetched_and_missing_origin_head_reported(tmp_path, spawned):
    repo = tmp_path / "r"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    b = resolve_base(repo, None, None)
    assert b.ref is None and b.commit is None and any("origin/HEAD" in p for p in b.problems)
    assert spawned
    for argv in spawned:
        assert not {"fetch", "ls-remote", "remote", "pull"} & set(argv)


def test_base_from_origin_head_read_locally(tmp_path, spawned):
    work, head = clone(tmp_path, T2)
    fetched(work, T2)  # a plain clone logs only origin/HEAD, which leaves the base unshown (review, PR 11 security)
    write(work, {"b.txt": "b\n"})
    commit_all(work, "two", T3)  # a base that is the head commit is refused (group B)
    b = resolve_base(work, None, T3)
    assert b.ref == "origin/main" and b.commit == head and len(b.problems) == 1
    assert b.problems[0] == "the base origin/main looks behind: origin/main was last updated before the session started"
    assert T2 not in b.problems[0]
    # a clone made after the session's first record is a change of the base during the session (group B)
    assert resolve_base(work, None, T1) == BaseInfo("origin/main", head, (), True)
    assert resolve_base(work, None, T2) == BaseInfo("origin/main", head, ())
    assert resolve_base(work, None, None) == BaseInfo("origin/main", head, (), False, True)
    for argv in spawned:
        assert not {"fetch", "ls-remote", "remote", "pull"} & set(argv)


def test_explicit_base(tmp_path, spawned):
    work, head = clone(tmp_path, T2)
    assert resolve_base(work, "main", T1) == BaseInfo("main", head, ())
    looks_behind = resolve_base(work, "main", T3)
    assert looks_behind.commit == head and "behind" in looks_behind.problems[0]
    missing = resolve_base(work, "nope", None)
    assert missing.ref == "nope" and missing.commit is None and "nope" in missing.problems[0]
    spawned.clear()
    option = resolve_base(work, "--output=x", None)
    assert option.commit is None and option.problems and spawned == []


def test_origin_head_naming_a_missing_branch(tmp_path):
    work, _ = clone(tmp_path, T2)
    run(work, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/gone")
    b = resolve_base(work, None, None)
    assert b.commit is None and "origin/gone" in b.problems[0]


def test_head_at_reads_reflog_by_time(tmp_path):
    repo = tmp_path / "r"
    c1 = make_repo(repo, {"a.txt": "a\n"}, when=T1)
    write(repo, {"a.txt": "b\n"})
    c2 = commit_all(repo, "two", T3)
    assert head_at(repo, "2026-11-30T09:00:00Z") is None
    assert head_at(repo, T1) == c1
    assert head_at(repo, "2026-12-02T09:00:00.000Z") == c1
    assert head_at(repo, "2026-12-04T09:00:00+00:00") == c2
    assert head_at(tmp_path, T1) is None


def test_hunks_since_includes_untracked(tmp_path):
    repo = tmp_path / "r"
    start = make_repo(repo, {"f.txt": "a\nb\nc\n", "gone.txt": "x\n", ".gitignore": "*.log\n"}, when=T1)
    write(repo, {"f.txt": "a\nB\nc\nd\n"})
    commit_all(repo, "two", T2)
    (repo / "gone.txt").unlink()
    write(repo, {"new/n.txt": "x\ny\n", "skip.log": "ignored\n", "empty.txt": ""})
    (repo / "bin.dat").write_bytes(b"\x00\x01")
    os.symlink("/etc/passwd", repo / "link")
    assert hunks_since(repo, start) == [
        Hunk("f.txt", 2, 1, 2, 1, ("b",), ("B",)),
        Hunk("f.txt", 3, 0, 4, 1, (), ("d",)),
        Hunk("gone.txt", 1, 1, 0, 0, ("x",), ()),
        Hunk("bin.dat", 0, 0, 0, 0, (), ()),
        Hunk("empty.txt", 0, 0, 0, 0, (), ()),
        Hunk("link", 0, 0, 1, 1, (), ("/etc/passwd",)),
        Hunk("new/n.txt", 0, 0, 1, 2, (), ("x", "y")),
    ]


@pytest.mark.skipif(os.name == "nt", reason='Windows refuses a double quote in a file name (not fixable; the quoting '
                    'of git paths with a quote is POSIX-only)')
def test_hunks_since_reads_odd_paths_and_dash_lines(tmp_path):
    repo = tmp_path / "r"
    name = "spé \"q\".txt"
    start = make_repo(repo, {name: "--- a/x\n+++ b/y\n"}, when=T1)
    write(repo, {name: "++ b/y\n"})
    assert hunks_since(repo, start) == [Hunk(name, 1, 2, 1, 1, ("--- a/x", "+++ b/y"), ("++ b/y",))]


def test_uncommitted_lists_changes_and_untracked_not_ignored(tmp_path):
    repo = tmp_path / "r"
    make_repo(repo, {"a.txt": "a\n", "b.txt": "b\n", "c.txt": "c\n", ".gitignore": "*.log\n"}, when=T1)
    write(repo, {"a.txt": "A\n", "d/new.txt": "n\n", "x.log": "x\n", "s.txt": "s\n"})
    (repo / "b.txt").unlink()
    run(repo, "add", "s.txt")
    assert uncommitted(repo) == [("M", "a.txt"), ("D", "b.txt"), ("?", "d/new.txt"), ("A", "s.txt")]
    assert uncommitted(tmp_path / "r" / "d") == uncommitted(repo)


def test_show_file_tree_time_and_commits(tmp_path):
    repo = tmp_path / "r"
    c1 = make_repo(repo, {"a.txt": "a\n"}, when=T1)
    write(repo, {"a.txt": "b\n"})
    c2 = commit_all(repo, "two", T2)
    c3 = commit_all(repo, "three", T3)
    assert show_file(repo, c1, "a.txt") == b"a\n"
    assert show_file(repo, c1, "missing.txt") is None
    assert show_file(repo, "-p", "a.txt") is None
    assert tree_of(repo, c1) != tree_of(repo, c2) and tree_of(repo, "nope") is None
    assert commit_time(repo, c2) == "2026-12-02T09:00:00+00:00"
    with pytest.raises(GitError):
        commit_time(repo, "nope")
    assert commits_after(repo, c1) == [c2, c3]
    assert commits_after(repo, c3) == []


def test_is_ignored(tmp_path):
    repo = tmp_path / "r"
    make_repo(repo, {".gitignore": "*.log\n", "kept.log": "k\n"}, when=T1)
    assert is_ignored(repo, "x.log") is True
    assert is_ignored(repo, "x.txt") is False
    assert is_ignored(repo, "-x.log") is True


def test_status_and_diff_never_start_git_in_a_submodule(tmp_path):
    repo = tmp_path / "r"
    start = make_repo(repo, {"a.txt": "a\n"}, when=T1)
    inner = repo / "inner"
    make_repo(inner, {".gitattributes": "* filter=x\n", "i.txt": "i\n"}, when=T1)
    marker = tmp_path / "marker"
    with (inner / ".git" / "config").open("a", encoding="utf-8") as f:
        f.write(f'[filter "x"]\n\tclean = touch {marker.as_posix()}\n')
    run(repo, "add", "inner")
    commit_all(repo, "add gitlink", T2)
    write(inner, {"i.txt": "changed\n"})
    marker.unlink(missing_ok=True)  # the fixture's own git add may run the filter
    assert uncommitted(repo) == []
    assert [h.path for h in hunks_since(repo, start)] == ["inner"]
    repo_facts(repo)
    commits_after(repo, start)
    assert not marker.exists()


def test_every_git_call_points_hooks_at_an_empty_folder_outside_any_repo(tmp_path, spawned, monkeypatch):
    make_repo(tmp_path / "r", {"a.txt": "a\n"}, when=T1)
    envs, real = [], gitrepo._run
    monkeypatch.setattr(gitrepo, "_run", lambda argv, cwd, env: (envs.append(env), real(argv, cwd, env))[1])
    repo_facts(tmp_path / "r")
    folder = gitrepo.no_hooks_dir()
    assert envs and all(env["GIT_CONFIG_COUNT"] for env in envs)
    for env in envs:
        fixed = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        assert fixed["core.hooksPath"] == folder and fixed["core.fsmonitor"] == "false"
    assert os.path.isdir(folder) and os.listdir(folder) == [] and not os.stat(folder).st_mode & 0o222
    assert gitrepo.no_hooks_dir() == folder
    done = gitrepo._run(["git", "rev-parse", "--show-toplevel"], folder, gitrepo._env())
    assert done.returncode != 0


@contextlib.contextmanager
def _non_utf8_name_allowed():
    """Skip the test when the filesystem refuses a file name that is not UTF-8 (APFS: EILSEQ)."""
    try:
        yield
    except OSError as err:
        if err.errno != errno.EILSEQ:
            raise
        pytest.skip(f"this filesystem refuses a file name that is not UTF-8 (errno {errno.EILSEQ}, EILSEQ)")


NO_NON_UTF8_NAMES = pytest.mark.skipif(
    os.name == "nt", reason="Windows file names are UTF-16: a name with the byte 0xff cannot be made (not fixable; "
                            "the property is POSIX-only)")


@NO_NON_UTF8_NAMES
def test_uncommitted_paths_round_trip_bytes_that_are_not_utf8(tmp_path):
    repo = tmp_path / "r"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    name = os.fsdecode(b"odd\xff.txt")
    with _non_utf8_name_allowed():
        (repo / name).write_text("x\n")
    assert uncommitted(repo) == [("?", name)] and os.fsencode(name) == b"odd\xff.txt"


def _odd(repo, text):
    """Write a file whose name is not UTF-8 and return its name as git paths carry it."""
    with (
        _non_utf8_name_allowed(),
        open(os.path.join(os.fsencode(repo), b"odd\xff.txt"), "w", encoding="utf-8") as f,
    ):
        f.write(text)
    return b"odd\xff.txt".decode("utf-8", errors="surrogateescape")


@NO_NON_UTF8_NAMES
def test_hunks_since_untracked_non_utf8_name(tmp_path):
    head = make_repo(tmp_path, {"a.txt": "a\n"}, when=T1)
    name = _odd(tmp_path, "z\n")
    assert Hunk(name, 0, 0, 1, 1, (), ("z",)) in hunks_since(tmp_path, head)


@NO_NON_UTF8_NAMES
def test_hunks_since_tracked_non_utf8_name(tmp_path):
    make_repo(tmp_path, {"a.txt": "a\n"}, when=T1)
    name = _odd(tmp_path, "z\n")
    head = commit_all(tmp_path, "odd", T2)
    _odd(tmp_path, "y\n")
    assert [h.path for h in hunks_since(tmp_path, head)] == [name]
    assert changed_paths(tmp_path, head) == [name]


def test_changed_paths_sorted_and_root_commit(tmp_path):
    root = make_repo(tmp_path, {"b.txt": "b\n", "a/c.txt": "c\n"}, when=T1)
    assert changed_paths(tmp_path, root) == ["a/c.txt", "b.txt"]
    write(tmp_path, {"b.txt": "bb\n"})
    assert changed_paths(tmp_path, commit_all(tmp_path, "m", T2)) == ["b.txt"]
    with pytest.raises(GitError):
        changed_paths(tmp_path, "--all")


def test_epoch_reads_zones_fractions_and_bare_times():
    assert epoch("2026-12-01T09:00:00Z") == epoch("2026-12-01T10:00:00+01:00") == epoch("2026-12-01T09:00:00")
    assert epoch("2026-12-01T09:00:00.5Z") == epoch("2026-12-01T09:00:00Z") + 0.5


OPS = ("pull", "merge", "rebase", "pull --rebase")


def _two_branches(tmp_path):
    """main, branch o (one commit) merged fast-forward at T2, a plain commit at T3, a branch s merged at T4."""
    make_repo(tmp_path, {"a.txt": "a\n"}, when=T1)
    run(tmp_path, "checkout", "-q", "-b", "s")
    write(tmp_path, {"s.txt": "s\n"})
    commit_all(tmp_path, "side", T1)
    run(tmp_path, "checkout", "-q", "main")
    run(tmp_path, "checkout", "-q", "-b", "o")
    write(tmp_path, {"b.txt": "b\n"})
    moved = commit_all(tmp_path, "o1", T2)
    run(tmp_path, "checkout", "-q", "main")
    run(tmp_path, "merge", "-q", "o", when=T2)
    write(tmp_path, {"c.txt": "c\n"})
    commit_all(tmp_path, "plain", T3)
    return moved


def test_head_after_command_takes_first_named_entry_in_window(tmp_path):
    moved = _two_branches(tmp_path)
    run(tmp_path, "merge", "-q", "--no-edit", "s", when=T4)
    assert gitrepo.head_after_command(tmp_path, T2, T4, OPS, "(start)", "(finish)") == moved
    assert gitrepo.head_after_command(tmp_path, T3, T4, OPS, "(start)", "(finish)") != moved
    assert gitrepo.head_after_command(tmp_path, T3, T4, ("commit",), "(start)", "(finish)") not in (None, moved)
    assert gitrepo.head_after_command(tmp_path, T2, T4, ("merg",), "(start)", "(finish)") is None
    assert gitrepo.head_after_command(tmp_path, "2030-01-01T00:00:00Z", "2030-01-02T00:00:00Z", OPS,
                                      "(start)", "(finish)") is None


def test_head_after_command_follows_a_rebase_to_its_finish(tmp_path):
    _two_branches(tmp_path)
    run(tmp_path, "rebase", "-q", "s", when=T4)
    done = run(tmp_path, "rev-parse", "HEAD").strip()
    assert gitrepo.head_after_command(tmp_path, T4, "2026-12-04T10:00:00Z", OPS, "(start)", "(finish)") == done
    assert gitrepo.head_after_command(tmp_path, T4, "2026-12-04T10:00:00Z", OPS, "(nope)", "(finish)") != done


def test_head_tree_at_reads_the_reflog_to_the_second(tmp_path):
    repo = tmp_path / "r"
    c1 = make_repo(repo, {"a.txt": "a\n"}, when=T1)
    write(repo, {"a.txt": "b\n"})
    c2 = commit_all(repo, "two", T3)
    assert head_tree_at(repo, "2026-11-30T09:00:00Z") is None
    assert head_tree_at(repo, "2026-12-02T09:00:00.000Z") == tree_of(repo, c1)
    assert head_tree_at(repo, "2026-12-03T09:00:01.000Z") == tree_of(repo, c2)
    # a reflog entry in the same second as the time asked may be just before or just after it: unknown
    assert head_tree_at(repo, "2026-12-03T09:00:00.000Z") is None
    assert head_tree_at(repo, "2026-12-03T09:00:00.999Z") is None
    assert head_tree_at(repo, "2026-12-01T09:00:00.500Z") is None
    assert head_tree_at(repo, "2026-12-03T08:59:59.999Z") == tree_of(repo, c1)


def test_head_tree_at_without_a_reflog_is_unknown(tmp_path):
    repo = tmp_path / "r"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    (repo / ".git" / "logs" / "HEAD").unlink()
    assert head_tree_at(repo, T3) is None
    assert head_tree_at(tmp_path, T3) is None


def test_gitlinks_lists_submodule_paths_without_entering_them(tmp_path, monkeypatch):
    repo = tmp_path / "r"
    make_repo(repo, {"a.txt": "a\n", "odd dir/b.txt": "b\n"}, when=T1)
    assert gitlinks(repo) == ()
    for name in ("inner", "odd dir/sub"):
        make_repo(repo / name, {"i.txt": "i\n"}, when=T1)
        run(repo, "add", name)
    commit_all(repo, "add gitlinks", T2)
    places, real = [], gitrepo._run

    def spy(argv, cwd, env):
        """Record where each git process starts and what it is asked."""
        places.append((cwd, argv))
        return real(argv, cwd, env)

    monkeypatch.setattr(gitrepo, "_run", spy)
    assert gitlinks(repo) == ("inner", "odd dir/sub")
    assert places and all(cwd == repo and not any("recurse" in a for a in argv) for cwd, argv in places)
    assert gitlinks(tmp_path) == ()


def test_last_reflog_time_of_a_ref(tmp_path):
    from session_verdict.gitrepo import last_reflog_time

    repo = tmp_path / "r"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    write(repo, {"a.txt": "b\n"})
    commit_all(repo, "two", T3)
    assert last_reflog_time(repo, "refs/heads/main") == epoch(T3)
    assert last_reflog_time(repo, "HEAD") == epoch(T3)
    assert last_reflog_time(repo, "refs/heads/none") is None
    (repo / ".git" / "logs" / "refs" / "heads" / "main").unlink()
    assert last_reflog_time(repo, "refs/heads/main") is None
    assert last_reflog_time(tmp_path, "HEAD") is None


# the user's global ignore file: read from the plain-text global config, nothing else of it applied

@pytest.fixture
def home(tmp_path, monkeypatch):
    """HOME in a tmp folder and no XDG_CONFIG_HOME, so git's global files are the test's own."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return folder


def _editor_files(repo):
    """A repo with an editor's files beside its own."""
    make_repo(repo, {"a.py": "a = 1\n"}, when=T1)
    write(repo, {".DS_Store": "Bud1", ".idea/workspace.xml": "<project/>\n", "b.py": "b = 1\n"})


def test_global_excludes_file_from_the_home_gitconfig(tmp_path, home):
    (home / ".gitignore_global").write_text(".DS_Store\n.idea/\n", encoding="utf-8")
    (home / ".gitconfig").write_text("[core]\n\texcludesFile = ~/.gitignore_global\n", encoding="utf-8")
    _editor_files(tmp_path / "r")
    assert uncommitted(tmp_path / "r") == [("?", "b.py")]
    assert is_ignored(tmp_path / "r", ".DS_Store")
    assert gitrepo.global_ignore().excludes == str(home / ".gitignore_global")


def test_global_excludes_from_xdg_config_and_the_home_file_wins(tmp_path, home, monkeypatch):
    xdg = tmp_path / "xdg"
    write(xdg, {"git/config": f"[core]\n\texcludesfile = {xdg.as_posix()}/git/one\n", "git/one": ".DS_Store\n",
                "git/two": ".idea/\n"})
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    _editor_files(tmp_path / "r")
    assert uncommitted(tmp_path / "r") == [("?", ".idea/workspace.xml"), ("?", "b.py")]
    (home / ".gitconfig").write_text(f"[core]\n\texcludesFile = {xdg.as_posix()}/git/two\n", encoding="utf-8")
    assert uncommitted(tmp_path / "r") == [("?", ".DS_Store"), ("?", "b.py")]


def test_global_excludes_default_is_the_xdg_ignore_file(tmp_path, home):
    write(home, {".config/git/ignore": ".DS_Store\n.idea/\n"})
    _editor_files(tmp_path / "r")
    assert uncommitted(tmp_path / "r") == [("?", "b.py")]
    assert gitrepo.global_ignore().excludes == str(home / ".config" / "git" / "ignore")


def test_nothing_else_of_the_global_config_is_applied(tmp_path, home, spawned):
    (home / ".gitconfig").write_text("[status]\n\tshowUntrackedFiles = no\n[core]\n\tpager = touch marker\n",
                                     encoding="utf-8")
    _editor_files(tmp_path / "r")
    assert ("?", "b.py") in uncommitted(tmp_path / "r")
    assert all(arg.split("=", 1)[0] != "core.pager" for argv in spawned for arg in argv)


@pytest.mark.parametrize("text, problem", [
    ("[core\n\texcludesFile = x\n", "could not be read"),
    ("[include]\n\tpath = ~/more.gitconfig\n", "includes other files"),
    ('[includeIf "gitdir:~/w/"]\n\tpath = ~/w.gitconfig\n', "includes other files"),
])
def test_an_unreadable_or_including_global_config_is_a_problem_not_a_crash(tmp_path, home, text, problem):
    (home / ".gitconfig").write_text(text, encoding="utf-8")
    _editor_files(tmp_path / "r")
    assert ("?", "b.py") in uncommitted(tmp_path / "r")
    found = gitrepo.global_ignore()
    assert problem in found.problem and f"`~{os.sep}.gitconfig`" in found.problem
    assert found.config_files == (str(home / ".config" / "git" / "config"), str(home / ".gitconfig"))


def test_an_including_global_config_that_names_the_file_itself_is_no_problem(tmp_path, home):
    (home / ".gitconfig").write_text("[include]\n\tpath = x\n[core]\n\texcludesFile = /g/ignore\n", encoding="utf-8")
    assert gitrepo.global_ignore().problem is None


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("2026-12-02T09:00:00Z", "2026-12-02T09:00:00+00:00"),
        ("2026-12-02T09:00:00+00:00", "2026-12-02T09:00:00+00:00"),
        ("2026-12-02T09:00:00+05:30\n", "2026-12-02T09:00:00+05:30"),
        ("2026-12-02T09:00:00-08:00", "2026-12-02T09:00:00-08:00"),
    ],
)
def test_normalize_commit_time_is_one_form_for_any_git(raw, want):
    assert normalize_commit_time(raw) == want
