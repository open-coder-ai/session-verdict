"""PR 11 review round 3, R3c: a base ref with no reflog of its own is accepted only when it equals the oldest pre-session entry."""
import json

from basemoved import PARTLY, UNSHOWN, assert_report
from gitfix import fetched, run
from test_cli import SETTING
from test_review_b_base import START, T1, clone, evil_clone, isolated  # noqa: F401
from test_review_r1s_base import REF, check_report, marker_clone

from session_verdict.gitrepo import resolve_base
from session_verdict.setting import load_setting

GOOD = {".session-verdict.json": json.dumps(SETTING)}


def own_log(work, ref=REF):
    """The path of a ref's own reflog file."""
    return work / ".git" / "logs" / ref


def test_a_fresh_clone_with_no_fetch_is_not_flagged_and_can_give_partly_done(tmp_path):
    work, base_commit, _ = clone(tmp_path, files=GOOD)
    assert not own_log(work).exists()
    base = resolve_base(work, None, START)
    assert base.commit == base_commit and base.moved is False and base.unshown is False
    # the setting is never read from a base derived from a ref; the fresh clone's hint only keeps the static verdict
    setting, gap = load_setting(work, base)
    assert setting is None and gap.code == "no_setting"
    report = check_report(tmp_path, work)
    assert report.startswith("# Session verdict: Partly done\n") and "not independent" in report
    assert "could not be shown unchanged" not in report


def test_update_ref_on_a_ref_with_no_log_of_its_own_reads_no_setting_runs_nothing_and_gives_partly_done(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    own_log(work).unlink(missing_ok=True)
    run(work, "config", "core.logAllRefUpdates", "false")
    run(work, "update-ref", REF, evil)
    assert not own_log(work).exists()
    base = resolve_base(work, None, START)
    assert base.commit == evil and base.unshown is True
    setting, gap = load_setting(work, base)
    assert setting is None and gap.code == "no_setting"
    assert_report(check_report(tmp_path, work), PARTLY, UNSHOWN, changed=True)
    assert not marker.exists()


def test_the_same_with_the_reflog_deleted_afterwards_gives_partly_done_and_runs_nothing(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    run(work, "update-ref", REF, evil)
    own_log(work).unlink()
    base = resolve_base(work, None, START)
    assert base.commit == evil and base.unshown is True
    assert_report(check_report(tmp_path, work), PARTLY, UNSHOWN, changed=True)
    assert not marker.exists()


def test_a_clone_whose_origin_head_log_is_missing_gives_partly_done_with_the_unshown_hint(tmp_path):
    work, base_commit, _ = clone(tmp_path, files=GOOD)
    own_log(work, "refs/remotes/origin/HEAD").unlink()
    base = resolve_base(work, None, START)
    assert base.commit == base_commit and base.unshown is True
    assert_report(check_report(tmp_path, work), PARTLY, UNSHOWN)


def test_a_clone_plus_a_fetch_before_the_session_is_still_not_flagged(tmp_path):
    work, base_commit, _ = clone(tmp_path, files=GOOD)
    fetched(work, T1)
    base = resolve_base(work, None, START)
    assert base.commit == base_commit and base.moved is False and base.unshown is False
    assert check_report(tmp_path, work).startswith("# Session verdict: Partly done\n")


def test_a_no_log_ref_moved_to_another_commit_that_the_logs_do_not_name_is_refused(tmp_path):
    work, evil = evil_clone(tmp_path)
    run(work, "config", "core.logAllRefUpdates", "false")
    run(work, "update-ref", REF, evil)
    assert resolve_base(work, None, START).unshown is True


def test_a_fresh_clone_with_no_known_session_start_stays_unshown(tmp_path):
    work, _, _ = clone(tmp_path, files=GOOD)
    assert resolve_base(work, None, None).unshown is True
