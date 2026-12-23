"""PR 11 security review S1: every watched ref needs its own pre-session reflog entry, else the setting is not read."""
import json

from basemoved import MOVED, PARTLY, UNSHOWN, assert_report
from gitfix import fetched, run
from htmltext import report_text
from test_cli import SID, done_session, state
from test_review_b_base import START, T1, T3, clone, evil_clone, isolated, point_origin_head_at  # noqa: F401

from session_verdict.cli import main
from session_verdict.gitrepo import resolve_base
from session_verdict.setting import load_setting

REF = "refs/remotes/origin/main"


def marker_clone(tmp_path):
    """A clone whose origin/main was fetched before the session, and an evil commit E under HEAD that would touch a marker."""
    work, evil = evil_clone(tmp_path)
    marker = tmp_path / "evil-ran"
    setting = {"schema": 1, "setup": [["python3", "-c", f"open({str(marker)!r}, 'w')"]], "commands": {"test": ["evil"]}}
    run(work, "checkout", "-q", "-b", "e3")
    (work / ".session-verdict.json").write_text(json.dumps(setting), encoding="utf-8")
    run(work, "add", "-A")
    run(work, "commit", "-q", "-m", "evil3", when=T3)
    evil = run(work, "rev-parse", "HEAD").strip()
    run(work, "checkout", "-q", "main")
    run(work, "merge", "-q", "--no-edit", evil, when=T3)
    run(work, "commit", "-q", "--allow-empty", "-m", "after", when=T3)
    return work, evil, marker


def check_report(tmp_path, work):
    """Run a default-base check of work and return its report."""
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    return report_text(state(tmp_path).joinpath("session-verdict-report.html"))


def test_update_ref_then_reflog_delete_of_the_base_ref_reads_no_setting_runs_nothing_and_gives_partly_done(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    run(work, "update-ref", REF, evil)
    run(work, "reflog", "expire", "--expire=all", REF)  # origin/HEAD keeps its pre-session clone entry
    base = resolve_base(work, None, START)
    assert base.commit == evil and base.unshown is True
    setting, gap = load_setting(work, base)
    assert setting is None and gap.code == "no_setting"
    report = check_report(tmp_path, work)
    assert not marker.exists()
    assert_report(report, PARTLY, UNSHOWN, changed=True)


def test_deleting_only_the_newest_reflog_entry_of_the_base_ref_reads_no_setting_runs_nothing_and_gives_partly_done(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    fetched(work, T1)
    run(work, "update-ref", REF, evil, when=T1)
    run(work, "reflog", "delete", f"{REF}@{{0}}")  # the older, pre-session entries stay; the ref still holds evil
    assert resolve_base(work, None, START).unshown is True
    assert_report(check_report(tmp_path, work), PARTLY, UNSHOWN, changed=True)
    assert not marker.exists()


def test_a_ref_whose_only_reflog_entry_is_dated_after_the_session_start_reads_no_setting_and_gives_partly_done(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    run(work, "update-ref", REF, evil, when=T3)  # no pre-session entry, one after the start
    base = resolve_base(work, None, START)
    assert base.commit == evil and (base.moved or base.unshown)
    setting, gap = load_setting(work, base)
    assert setting is None and gap.code == "no_setting"
    assert_report(check_report(tmp_path, work), PARTLY, MOVED, changed=True)
    assert not marker.exists()


def test_a_pre_session_entry_on_the_base_ref_alone_does_not_show_origin_head_unchanged(tmp_path):
    work, evil = evil_clone(tmp_path)
    point_origin_head_at(work, "evil", evil)
    run(work, "reflog", "expire", "--expire=all", "--all")
    fetched(work, T1, "refs/remotes/origin/evil")
    assert resolve_base(work, None, START).unshown is True


def test_a_fresh_clone_with_no_reflog_for_its_base_ref_still_gives_a_verdict_and_reads_the_setting(tmp_path):
    work, _, _ = clone(tmp_path, files={".session-verdict.json": json.dumps({"schema": 1, "commands": {}})})
    assert resolve_base(work, None, START).unshown is False  # R3c: its commit is the oldest pre-session entry of origin/HEAD's log
    assert check_report(tmp_path, work).startswith("# Session verdict: ")


def test_a_clone_plus_a_fetch_before_the_session_is_not_flagged(tmp_path):
    work, base_commit, _ = clone(tmp_path)
    fetched(work, T1)
    base = resolve_base(work, None, START)
    assert base.commit == base_commit and base.moved is False and base.unshown is False
