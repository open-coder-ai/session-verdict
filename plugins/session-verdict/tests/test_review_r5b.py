"""PR 11 review round 5 S1: a no-log base ref needs origin/HEAD's own clone entry; HEAD's log only agrees."""
from basemoved import PARTLY, UNSHOWN, assert_report
from gitfix import fetched, run
from test_review_b_base import START, T1, T3, isolated  # noqa: F401
from test_review_r1s_base import REF, check_report, marker_clone
from test_review_r3c import GOOD, clone, own_log

from session_verdict.gitrepo import resolve_base

ORIGIN_HEAD = "refs/remotes/origin/HEAD"


def forge_head_log(work, evil):
    """Empty HEAD's log, then write a null-old, clone-worded, backdated entry for the evil commit on an unborn branch."""
    run(work, "reflog", "expire", "--expire=all", "HEAD")
    run(work, "symbolic-ref", "HEAD", "refs/heads/fresh")
    run(work, "update-ref", "-m", "clone: from evil", "refs/heads/fresh", evil, when=T1)
    assert own_log(work, "HEAD").read_text().splitlines()[0].startswith("0" * 40)
    run(work, "commit", "-q", "--allow-empty", "-m", "on top", when=T3)


def test_s1_a_forged_unborn_branch_head_log_runs_nothing_and_gives_partly_done_with_the_unshown_hint(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    forge_head_log(work, evil)
    run(work, "update-ref", REF, evil)
    own_log(work).unlink(missing_ok=True)
    assert resolve_base(work, None, START).commit == evil
    assert resolve_base(work, None, START).unshown is True
    assert_report(check_report(tmp_path, work), PARTLY, UNSHOWN)
    assert not marker.exists()


def test_s1_with_origin_head_s_log_expired_too_runs_nothing_and_gives_partly_done_with_the_unshown_hint(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    forge_head_log(work, evil)
    run(work, "reflog", "expire", "--expire=all", ORIGIN_HEAD)
    run(work, "update-ref", REF, evil)
    own_log(work).unlink(missing_ok=True)
    assert resolve_base(work, None, START).unshown is True
    assert_report(check_report(tmp_path, work), PARTLY, UNSHOWN)
    assert not marker.exists()


def test_s1_a_head_log_that_disagrees_with_origin_head_s_clone_entry_is_refused(tmp_path):
    work, base_commit, head = clone(tmp_path, files=GOOD)
    assert resolve_base(work, None, START).unshown is False
    run(work, "reflog", "expire", "--expire=all", "HEAD")
    run(work, "symbolic-ref", "HEAD", "refs/heads/fresh")
    run(work, "update-ref", "-m", "clone: from elsewhere", "refs/heads/fresh", head, when=T1)
    assert head != base_commit
    assert resolve_base(work, None, START).unshown is True


def test_s1_a_fresh_clone_with_no_fetch_is_partly_done_and_not_independent(tmp_path):
    work, base_commit, _ = clone(tmp_path, files=GOOD)
    assert not own_log(work).exists()
    assert own_log(work, ORIGIN_HEAD).exists()
    base = resolve_base(work, None, START)
    assert base.commit == base_commit and base.unshown is False
    report = check_report(tmp_path, work)
    assert report.startswith("# Session verdict: Partly done\n") and "not independent" in report


def test_s1_a_clone_with_a_fetch_is_partly_done(tmp_path):
    work, _, _ = clone(tmp_path, files=GOOD)
    fetched(work, T1)
    assert own_log(work).exists()
    assert resolve_base(work, None, START).unshown is False
    assert check_report(tmp_path, work).startswith("# Session verdict: Partly done\n")
