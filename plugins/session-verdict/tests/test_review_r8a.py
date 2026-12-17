"""Review R8a: every git call runs under a fixed config with no cached guard; the logs/HEAD read is bounded."""
import os
import tracemalloc

import pytest
from gitfix import commit_all, fetched, make_repo, run, write
from test_review_b_base import isolated  # noqa: F401
from test_review_e_base_provenance import with_remote
from test_review_r1s_base import REF, check_report, marker_clone

from session_verdict import gitrepo
from session_verdict.gitrepo import UnsafeRepoConfig, git, hunks_since

T1 = "2026-12-01T09:00:00Z"
T2 = "2026-12-01T10:00:00Z"


def plant(repo, text):
    """Append text to the repo's own config."""
    with open(repo / ".git" / "config", "a", encoding="utf-8") as f:
        f.write(text)


def partial_clone(tmp_path):
    """A blobless clone of a two-commit remote, and the first commit; the second commit's blobs are not local."""
    remote = tmp_path / "remote"
    first = make_repo(remote, {"a.txt": "one\n"}, when=T1)
    run(remote, "config", "uploadpack.allowFilter", "true")
    run(remote, "config", "uploadpack.allowAnySHA1InWant", "true")
    write(remote, {"a.txt": "two\n"})
    commit_all(remote, "two", T2)
    run(tmp_path, "-c", "protocol.file.allow=always", "clone", "-q", "--no-checkout", "--filter=blob:none",
        f"file://{remote}", "work")
    return tmp_path / "work", first


def test_sv1_ext_remote_in_a_partial_clone_runs_nothing(tmp_path):
    work, first = partial_clone(tmp_path)
    marker = tmp_path / "ext-ran"
    script = tmp_path / "ext.sh"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)
    run(work, "checkout", "-q", "--detach", first)
    second = run(work, "rev-parse", "origin/main").strip()
    run(work, "config", "remote.origin.url", f"ext::{script}")
    plant(work, '[protocol "ext"]\n\tallow = always\n')
    try:
        hunks_since(work, second)  # its blobs are not local: git would fetch them from the promisor remote
    except gitrepo.GitError:
        pass
    assert not marker.exists()


@pytest.mark.parametrize("first_call", [False, True])
def test_sv2_a_clean_filter_planted_after_the_first_git_call_is_refused(tmp_path, first_call):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n", ".gitattributes": "* filter=x\n"}, when=T1)
    marker = tmp_path / "ran"
    if first_call:
        git(repo, "status")
    plant(repo, f"[filter \"x\"]\n\tclean = touch '{marker}'; cat\n")
    write(repo, {"a.txt": "changed\n"})
    with pytest.raises(UnsafeRepoConfig):
        git(repo, "status")
    with pytest.raises(UnsafeRepoConfig):
        hunks_since(repo, "HEAD")
    assert not marker.exists()


PLANTS = {
    "clean": '[filter "x"]\n\tclean = touch __M__; cat\n',
    "smudge": '[filter "x"]\n\tsmudge = touch __M__; cat\n',
    "textconv": '[diff "x"]\n\ttextconv = touch __M__; cat\n',
    "external": "[diff]\n\texternal = touch __M__\n",
    "fsmonitor": "[core]\n\tfsmonitor = touch __M__\n",
    "hookspath": "[core]\n\thooksPath = __D__\n",
    "ssh": "[core]\n\tsshCommand = touch __M__\n",
    "credential": "[credential]\n\thelper = !touch __M__\n",
    "pager": "[core]\n\tpager = touch __M__\n",
    "alias": "[alias]\n\tstatus = !touch __M__\n\tdiff = !touch __M__\n",
    "include": "[include]\n\tpath = __D__/inc.cfg\n",
    "includeif": '[includeIf "gitdir:**"]\n\tpath = __D__/inc.cfg\n',
}


@pytest.mark.parametrize("name", sorted(PLANTS))
@pytest.mark.parametrize("first_call", [False, True])
def test_planted_config_runs_nothing_before_or_after_the_first_call(tmp_path, name, first_call):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n", ".gitattributes": "* filter=x diff=x\n"}, when=T1)
    marker = tmp_path / "ran"
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for hook in ("post-checkout", "pre-commit", "post-commit", "reference-transaction", "fsmonitor-watchman"):
        (hooks / hook).write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
        (hooks / hook).chmod(0o755)
    (tmp_path / "inc.cfg").write_text(f"[core]\n\tfsmonitor = touch '{marker}'\n", encoding="utf-8")
    if first_call:
        git(repo, "status")
    plant(repo, PLANTS[name].replace("__M__", f"'{marker}'").replace("__D__", str(tmp_path)))
    write(repo, {"a.txt": "changed\n", "new.txt": "n\n"})
    for call in (lambda: git(repo, "status"), lambda: git(repo, "diff"), lambda: hunks_since(repo, "HEAD"),
                 lambda: git(repo, "log", "-p"), lambda: gitrepo.repo_facts(repo)):
        try:
            call()
        except gitrepo.GitError:
            pass
    assert not marker.exists()


def test_every_call_runs_under_the_fixed_config(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    seen = []
    real = gitrepo._run

    def spy(argv, cwd, env):
        seen.append((argv, env))
        return real(argv, cwd, env)

    monkeypatch.setattr(gitrepo, "_run", spy)
    git(repo, "status")
    env = seen[-1][1]
    pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert pairs["protocol.ext.allow"] == "never" and pairs["core.fsmonitor"] == "false"
    assert env["GIT_NO_LAZY_FETCH"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull and env["GIT_CONFIG_NOSYSTEM"] == "1"


def head_agrees_peak(repo, extra_mib):
    """Whether _head_agrees holds and its peak traced memory, with a first log line followed by extra_mib of filler."""
    commit = run(repo, "rev-parse", "HEAD").strip()
    first = f"{'0' * 40} {commit} A <a@example.invalid> 1764579600 +0000\tclone: from x\n"
    with open(repo / ".git" / "logs" / "HEAD", "wb") as f:
        f.write(first.encode())
        f.writelines(b"x" * (1 << 20) for _ in range(extra_mib))
    git(repo, "status")
    tracemalloc.start()
    try:
        agrees = gitrepo._head_agrees(repo, commit)
        return agrees, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_sv10_head_agreement_reads_a_bounded_prefix_of_a_huge_log(tmp_path):
    small, big = tmp_path / "small", tmp_path / "big"
    make_repo(small, {"a.txt": "a\n"}, when=T1)
    make_repo(big, {"a.txt": "a\n"}, when=T1)
    agrees_small, peak_small = head_agrees_peak(small, 0)
    agrees_big, peak_big = head_agrees_peak(big, 64)
    assert agrees_small is True and agrees_big is True
    assert peak_big - peak_small < 1 << 20  # unfixed: the whole 64 MiB log was read and decoded


@pytest.mark.parametrize("expire", [False, True])
def test_sv12_expiring_only_the_origin_head_reflog_does_not_change_the_verdict(tmp_path, expire):
    work, _ = with_remote(tmp_path)
    fetched(work, T1)
    if expire:
        run(work, "reflog", "expire", "--expire=all", "refs/remotes/origin/HEAD")
    assert check_report(tmp_path, work).splitlines()[0] == "# Session verdict: Partly done"


def test_sv12_the_reflog_is_a_footer_hint_on_a_marker_clone(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    before = check_report(tmp_path, work).splitlines()[0]
    run(work, "update-ref", REF, evil)
    run(work, "reflog", "expire", "--expire=all", REF)
    report = check_report(tmp_path, work)
    assert report.splitlines()[0] == before and "Can't tell" not in before
    assert not marker.exists()
