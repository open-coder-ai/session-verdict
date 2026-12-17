"""PR 11 review round 4 S-C: a ref with no log is accepted only on the oldest entry of a log that a clone-like entry begins."""
import re
import time

from basemoved import PARTLY, UNSHOWN, assert_report
from gitfix import run
from test_review_b_base import START, T1, T2, T3, isolated  # noqa: F401
from test_review_r1s_base import REF, check_report, marker_clone
from test_review_r3c import GOOD, clone, own_log

from session_verdict.gitrepo import resolve_base


def backdated_head(work, evil):
    """Wipe HEAD's reflog, then log a reset to the evil commit at T1 and leave evil an ancestor of a later HEAD."""
    run(work, "reflog", "expire", "--expire=all", "HEAD")
    run(work, "reset", "-q", "--hard", evil, when=T1)
    run(work, "commit", "-q", "--allow-empty", "-m", "after", when=T3)


def refused(tmp_path, work, marker):
    """The base resolves to the evil commit, is flagged, runs nothing, and the verdict is Partly done, with the hint."""
    base = resolve_base(work, None, START)
    assert base.unshown is True
    assert_report(check_report(tmp_path, work), PARTLY, UNSHOWN)
    assert not marker.exists()


def test_n2_expired_head_log_backdated_reset_and_deleted_ref_log_runs_nothing_and_gives_partly_done_with_the_unshown_hint(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    backdated_head(work, evil)
    run(work, "update-ref", REF, evil)
    own_log(work).unlink(missing_ok=True)
    assert resolve_base(work, None, START).commit == evil
    refused(tmp_path, work, marker)


def test_n2_with_a_backdated_commit_runs_nothing_and_gives_partly_done_with_the_unshown_hint(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    run(work, "reflog", "expire", "--expire=all", "HEAD")
    run(work, "checkout", "-q", "--detach", evil, when=T1)
    run(work, "checkout", "-q", "main", when=T3)
    run(work, "update-ref", REF, evil)
    own_log(work).unlink(missing_ok=True)
    refused(tmp_path, work, marker)


def test_n5b_a_packed_refs_rewrite_runs_nothing_and_gives_partly_done_with_the_unshown_hint(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    backdated_head(work, evil)
    run(work, "pack-refs", "--all")
    packed = work / ".git" / "packed-refs"
    old = run(work, "rev-parse", REF).strip()
    packed.write_bytes(packed.read_bytes().replace(old.encode(), evil.encode()))
    own_log(work).unlink(missing_ok=True)
    assert resolve_base(work, None, START).commit == evil
    refused(tmp_path, work, marker)


def test_n4c_origin_head_pointed_at_a_no_log_ref_with_a_handwritten_backdated_log_runs_nothing_and_gives_partly_done_with_the_unshown_hint(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    backdated_head(work, evil)
    run(work, "config", "core.logAllRefUpdates", "false")
    run(work, "update-ref", "refs/remotes/origin/evil", evil)
    run(work, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/evil")
    ident = "Fixture Author <fixture@example.invalid>"
    when = int(time.mktime(time.strptime(T1, "%Y-%m-%dT%H:%M:%SZ")))
    own_log(work, "refs/remotes/origin/HEAD").write_text(f"{'0' * 40} {evil} {ident} {when} +0000\tcommit: backdated\n", encoding="utf-8")
    refused(tmp_path, work, marker)


def test_n2c_expiring_the_oldest_entries_leaves_a_commit_entry_that_is_refused(tmp_path):
    work, _, _ = marker_clone(tmp_path)
    run(work, "reflog", "expire", "--expire=2026-12-01T09:30:00Z", "HEAD")
    first = own_log(work, "HEAD").read_text().splitlines()[0]
    assert "clone: from" not in first
    run(work, "update-ref", REF, first.split()[1])
    own_log(work).unlink(missing_ok=True)
    assert resolve_base(work, None, START).unshown is True


def fall(path):
    """Rewrite the last entry of a reflog with a time before the one above it."""
    lines = path.read_text().splitlines()
    lines.append(re.sub(r" \d+ ([+-]\d{4})", " 1 \\1", lines[0], count=1))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_a_reflog_whose_times_fall_is_refused(tmp_path):
    work, _, _ = clone(tmp_path, files=GOOD)
    fall(own_log(work, "HEAD"))
    assert resolve_base(work, None, START).unshown is False  # origin/HEAD's own log still shows it
    fall(own_log(work, "refs/remotes/origin/HEAD"))
    assert resolve_base(work, None, START).unshown is True


def test_a_fresh_clone_with_no_fetch_still_gives_partly_done(tmp_path):
    work, base_commit, _ = clone(tmp_path, files=GOOD)
    assert not own_log(work).exists()
    base = resolve_base(work, None, START)
    assert base.commit == base_commit and base.unshown is False
    assert check_report(tmp_path, work).startswith("# Session verdict: Partly done\n")
