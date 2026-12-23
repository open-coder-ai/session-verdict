"""R8c, review of R8a: a lookup git could not finish caps every claim; a work tree outside the repo; borrowed objects."""
import json
import subprocess
import time
from types import SimpleNamespace

import pytest
from gitfix import commit_all, make_repo, run, sha, write
from htmltext import report_text
from test_cli import SETTING, SID, state
from test_cli import session as cli_session
from test_review_b_base import T1, T3, isolated  # noqa: F401

from session_verdict import findings
from session_verdict.cli import main
from session_verdict.gitrepo import UnsafeRepoConfig, hunks_since
from session_verdict.rerun import prepare_copy

# the review of R8a: a lookup git could not finish is a gap on every claim, never silence

def missing_base_blob_clone(tmp_path):
    """A promisor clone whose pre-session blob is gone and cannot be fetched, with an unexplained committed edit on top."""
    remote = tmp_path / "remote"
    make_repo(remote, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(SETTING)}, when=T1)
    run(tmp_path, "clone", "-q", str(remote), "work", when=T1)
    work = tmp_path / "work"
    blob = run(work, "rev-parse", "HEAD:app.py").strip()
    write(work, {"app.py": "x = 2\n"})
    commit_all(work, "edit with no agent record", T3)
    run(work, "config", "remote.origin.promisor", "true")
    run(work, "config", "extensions.partialClone", "origin")
    gone = work / ".git" / "objects" / blob[:2] / blob[2:]
    gone.chmod(0o600)  # git writes objects read-only, which Windows will not unlink
    gone.unlink()
    return work


def _report(tmp_path, work):
    """The report of a check of work, whose session ran its tests and claims they pass."""
    w = cli_session(tmp_path, work)
    w.say("All 3 tests pass.")
    w.finish()
    assert main(["check", "--session", SID, "--repo", str(work), "--base", sha(work)]) == 0
    return report_text(state(tmp_path).joinpath("session-verdict-report.html"))


def test_a_missing_base_blob_in_a_promisor_clone_caps_the_verdict(tmp_path):
    report = _report(tmp_path, missing_base_blob_clone(tmp_path))
    assert report.splitlines()[0] != "# Session verdict: Done"
    assert "did not look" in report


def test_the_same_repo_with_its_blob_is_done(tmp_path):
    remote = tmp_path / "remote"
    make_repo(remote, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(SETTING)}, when=T1)
    run(tmp_path, "clone", "-q", str(remote), "work", when=T1)
    assert _report(tmp_path, tmp_path / "work").splitlines()[0] == "# Session verdict: Done"


def test_changed_after_session_says_so_when_git_cannot_list_the_commits(tmp_path, monkeypatch):
    def broken(top, start):
        raise findings.GitError("bad object")

    monkeypatch.setattr(findings, "commits_after", broken)
    timeline = SimpleNamespace(events=[SimpleNamespace(timestamp="2026-12-02T09:00:00Z")])
    attribution = SimpleNamespace(start="abc", unattributed=[SimpleNamespace(path="a.txt")])
    gaps = findings.changed_after_session(tmp_path, timeline, attribution)
    assert [(g.code, g.affects) for g in gaps] == [("changed_after_session_failed", ("every",))]
    assert "bad object" in gaps[0].text


# the review of R8a: a work tree outside the repo, and borrowed objects in the re-run copy

def test_core_worktree_outside_the_repo_is_refused_at_once(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    run(repo, "config", "core.worktree", "/")
    started = time.monotonic()
    with pytest.raises(UnsafeRepoConfig):
        hunks_since(repo, "HEAD")
    assert time.monotonic() - started < 5  # unfixed: ls-files walked the whole disk until its 60 s timeout


def test_core_worktree_that_leads_back_to_the_repo_is_allowed(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    run(repo, "config", "core.worktree", str(repo))
    assert hunks_since(repo, "HEAD") == []


def test_the_copy_borrows_no_objects_from_outside_the_repo(tmp_path):
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    make_repo(inside, {"f.txt": "one\n"}, when=T1)
    make_repo(outside, {"s.txt": "secret\n"}, when=T1)
    blob = run(outside, "rev-parse", "HEAD:s.txt").strip()
    info = inside / ".git" / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / "alternates").write_text(f"{outside / '.git' / 'objects'}\n", encoding="utf-8")
    prepare_copy(inside, tmp_path / "copy")
    assert not (tmp_path / "copy" / ".git" / "objects" / "info" / "alternates").exists()
    seen = subprocess.run(["git", "cat-file", "-e", blob], cwd=tmp_path / "copy", capture_output=True, check=False)
    assert seen.returncode != 0


def test_a_repo_whose_own_objects_live_in_an_alternate_is_still_copied(tmp_path):
    source, shared = tmp_path / "source", tmp_path / "shared"
    make_repo(source, {"f.txt": "one\n"}, when=T1)
    run(tmp_path, "clone", "-q", "--shared", str(source), "shared")
    info = shared / ".git" / "objects" / "info"
    assert (info / "alternates").exists()
    prepare_copy(shared, tmp_path / "copy")
    assert run(tmp_path / "copy", "rev-parse", "HEAD:f.txt").strip() == run(shared, "rev-parse", "HEAD:f.txt").strip()
