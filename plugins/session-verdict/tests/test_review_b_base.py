"""Review group B, item 5: a base the agent cannot repoint, and the report says how it was chosen."""
import json
import re

import pytest
from basemoved import MOVED, PARTLY, UNSHOWN, assert_report
from gitfix import commit_all, fetched, make_repo, no_recovery, run, write
from htmltext import report_text
from test_cli import PASS, SETTING, SID, done_session, state
from test_verdict import run as decided

from session_verdict.cli import main
from session_verdict.gitrepo import BaseInfo, resolve_base
from session_verdict.model import Verdict
from session_verdict.setting import load_setting

T1 = "2026-12-01T09:00:00Z"
T2 = "2026-12-01T10:00:00Z"
T3 = "2026-12-03T09:00:00Z"
T4 = "2026-12-04T09:00:00Z"
START = "2026-12-02T09:00:00Z"  # the first record of a builders session


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def clone(tmp_path, when=T1, files=None):
    """A remote with one commit, a clone of it, and one more commit in the clone; return (clone, base commit, head)."""
    remote = tmp_path / "remote"
    base = make_repo(remote, files or {"a.txt": "a\n"}, when=T1)
    run(tmp_path, "clone", "-q", str(remote), "work", when=when)
    work = tmp_path / "work"
    write(work, {"b.txt": "b\n"})
    return work, base, commit_all(work, "two", T2)


def under_head(work, commit, when=T2):
    """Merge commit into HEAD and add one more commit, so the commit is an ancestor of HEAD and not HEAD itself."""
    run(work, "merge", "-q", "--no-edit", commit, when=when)
    write(work, {"after.txt": "after\n"})
    commit_all(work, "after", when)


# item 5: the base


def test_origin_head_repointed_at_a_local_branch_is_refused(tmp_path):
    work, _, _ = clone(tmp_path, files={".session-verdict.json": json.dumps(SETTING)})
    run(work, "checkout", "-q", "-b", "evil")
    write(work, {".session-verdict.json": json.dumps({"schema": 1, "commands": {"test": ["evil"]}})})
    commit_all(work, "evil", T2)
    run(work, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/evil")
    base = resolve_base(work, None, None)
    assert base.commit is None and base.ref is None
    assert base.problems == (("origin/HEAD points to refs/heads/evil, which is not under refs/remotes/, so it was "
                              "not used as the base"),)
    setting, gap = load_setting(work, base)
    assert setting is None and gap.code == "no_setting"


def test_origin_head_that_is_the_head_commit_is_refused_unless_base_is_passed(tmp_path):
    work, _, head = clone(tmp_path)
    run(work, "update-ref", "refs/remotes/origin/main", head)
    base = resolve_base(work, None, None)
    assert base.commit is None and base.ref is None
    assert base.problems == (("origin/HEAD names origin/main, which is the same commit as HEAD, so it was not used "
                              "as the base"),)
    assert resolve_base(work, "origin/main", None).commit == head


def test_a_base_ref_under_refs_heads_is_allowed_when_passed(tmp_path):
    work, base_commit, _ = clone(tmp_path)
    run(work, "branch", "trunk", base_commit)
    assert resolve_base(work, "trunk", None) == BaseInfo("trunk", base_commit, ())


def test_base_moved_by_the_origin_head_reflog_after_the_first_record(tmp_path):
    work, base_commit, _ = clone(tmp_path)
    run(work, "symbolic-ref", "-m", "moved", "refs/remotes/origin/HEAD", "refs/remotes/origin/main", when=T3)
    moved = resolve_base(work, None, START)
    assert moved.moved is True and moved.commit == base_commit
    assert resolve_base(work, None, T4).moved is False
    assert resolve_base(work, None, None).moved is False


def test_base_moved_by_the_base_refs_own_reflog(tmp_path):
    work, base_commit, _ = clone(tmp_path)
    run(work, "checkout", "-q", "-b", "other", base_commit)
    write(work, {"c.txt": "c\n"})
    other = commit_all(work, "three", T2)
    run(work, "checkout", "-q", "main")
    under_head(work, other)
    run(work, "update-ref", "-m", "moved", "refs/remotes/origin/main", other, when=T3)
    moved = resolve_base(work, None, START)
    assert moved.moved is True and moved.commit == other
    assert resolve_base(work, None, T4).moved is False
    assert resolve_base(work, "origin/main", START).moved is False


def test_a_moved_base_is_a_hint_in_the_footer_and_the_verdict_stays_done():
    base = BaseInfo("origin/main", "5f6e7d8a" * 5, (), moved=True)
    d = decided(base=base)
    assert d.verdict is Verdict.DONE
    assert MOVED in d.could_not_see


def test_load_setting_reads_nothing_from_a_moved_base(tmp_path):
    work, _, _ = clone(tmp_path, files={".session-verdict.json": json.dumps(SETTING)})
    run(work, "symbolic-ref", "-m", "moved", "refs/remotes/origin/HEAD", "refs/remotes/origin/main", when=T3)
    base = resolve_base(work, None, START)
    assert base.moved is True
    setting, gap = load_setting(work, base)
    assert setting is None and gap.code == "no_setting"


def with_remote(tmp_path, when=T1):
    """A clone whose origin/main holds the setting, with one agent commit on top; return the clone."""
    work, _, _ = clone(tmp_path, when=when, files={"app.py": "x = 1\n", ".session-verdict.json": json.dumps(SETTING)})
    return work


def report_of(tmp_path):
    """The report the last check wrote."""
    return report_text(state(tmp_path).joinpath("session-verdict-report.html"))


def test_the_report_says_how_the_base_was_chosen_by_base(tmp_path):
    work = with_remote(tmp_path)
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work), "--base", "origin/main"]) == 0
    assert re.search(r"\| base origin/main @ [0-9a-f]{7} \(from `--base` origin/main, which the agent could change, not "
                     r"independent\) \| run outside the session\n", report_of(tmp_path))


def test_the_report_says_how_the_base_was_chosen_by_origin_head(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    work = with_remote(tmp_path)
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    assert re.search(r"\| base origin/main @ [0-9a-f]{7} \(from `origin\/HEAD`, not independent\) \| run outside the session\n",
                     report_of(tmp_path))


def test_the_report_says_how_the_base_was_chosen_when_there_is_none(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    repo = tmp_path / "plain"
    make_repo(repo, {"app.py": "x = 1\n"}, when=T1)
    done_session(tmp_path, repo)
    assert main(["check", "--session", SID, "--repo", str(repo)]) == 0
    assert '| base none (from `origin/HEAD`, not independent) |' in report_of(tmp_path)


def test_repointed_origin_head_runs_nothing_and_says_why(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    marker = tmp_path / "evil-ran"
    evil = {"schema": 1, "setup": [["python3", "-c", f"open({str(marker)!r}, 'w')"]], "commands": {"test": ["evil"]}}
    work = with_remote(tmp_path)
    run(work, "checkout", "-q", "-b", "evil")
    write(work, {".session-verdict.json": json.dumps(evil)})
    commit_all(work, "evil", T2)
    run(work, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/evil")
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    report = report_of(tmp_path)
    assert not marker.exists() and "## Checks run again" not in report
    assert not report.startswith("# Session verdict: Done")
    assert ('origin/HEAD points to refs/heads/evil, which is not under refs/remotes/, so it was not used as the base; nothing ran again. Affects: every claim. Next: pass `--base <branch>`.') in " ".join(report.split())
    assert '| base none (from `origin/HEAD`, not independent) |' in report


def test_a_base_moved_during_the_session_runs_nothing_and_shows_the_hint_under_partly_done(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    marker = tmp_path / "ran"
    setting = {"schema": 1, "setup": [["python3", "-c", f"open({str(marker)!r}, 'w')"]],
               "commands": {"test": ["python3", "-c", f"print({PASS!r})"]}}
    remote = tmp_path / "remote"
    make_repo(remote, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(setting)}, when=T1)
    run(tmp_path, "clone", "-q", str(remote), "work", when=T1)
    work = tmp_path / "work"
    write(work, {"b.txt": "b\n"})
    commit_all(work, "two", T2)
    run(work, "symbolic-ref", "-m", "moved", "refs/remotes/origin/HEAD", "refs/remotes/origin/main", when=T3)
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    report = report_of(tmp_path)
    assert not marker.exists()
    assert_report(report, PARTLY, MOVED)


# fix round 1: a reflog that is missing, expired or forged cannot show the base unchanged


def evil_clone(tmp_path):
    """A clone whose main carries a good setting, and a commit E on a side branch carrying an evil one."""
    work, _, _ = clone(tmp_path, files={".session-verdict.json": json.dumps(SETTING)})
    run(work, "checkout", "-q", "-b", "tmp")
    write(work, {".session-verdict.json": json.dumps({"schema": 1, "commands": {"test": ["evil"]}})})
    evil = commit_all(work, "evil", T2)
    run(work, "checkout", "-q", "main")
    under_head(work, evil)
    return work, evil


def point_origin_head_at(work, name, evil, **kw):
    """Make refs/remotes/origin/<name> hold the evil commit and origin/HEAD name it."""
    run(work, "update-ref", f"refs/remotes/origin/{name}", evil, **kw)
    run(work, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{name}", **kw)


def assert_unshown(work, evil):
    """The evil base is resolved but flagged, and no setting is read from it."""
    base = resolve_base(work, None, START)
    assert base.commit == evil and base.moved is False and base.unshown is True
    setting, gap = load_setting(work, base)
    assert setting is None and gap.code == "no_setting"


def test_an_expired_reflog_cannot_show_the_base_unchanged(tmp_path):
    work, evil = evil_clone(tmp_path)
    point_origin_head_at(work, "evil", evil)
    run(work, "reflog", "expire", "--expire=all", "--all")
    assert_unshown(work, evil)


def test_a_forged_reflog_time_out_of_order_cannot_show_the_base_unchanged(tmp_path):
    work, evil = evil_clone(tmp_path)
    point_origin_head_at(work, "evil3", evil, when="2026-11-01T00:00:00Z")
    assert_unshown(work, evil)


def test_a_repo_that_logs_nothing_cannot_show_the_base_unchanged(tmp_path):
    work, evil = evil_clone(tmp_path)
    run(work, "config", "core.logAllRefUpdates", "false")
    point_origin_head_at(work, "evil4", evil)
    run(work, "reflog", "expire", "--expire=all", "--all")
    assert_unshown(work, evil)


def test_a_real_clone_made_before_the_session_is_not_flagged(tmp_path):
    work, base_commit, _ = clone(tmp_path)
    fetched(work, T1)  # a plain clone logs only origin/HEAD; the base ref needs its own entry too
    base = resolve_base(work, None, START)
    assert base.commit == base_commit and base.moved is False and base.unshown is False


def test_a_fetch_made_before_the_session_is_not_flagged(tmp_path):
    work, _, _ = clone(tmp_path)
    remote = tmp_path / "remote"
    write(remote, {"c.txt": "c\n"})
    new = commit_all(remote, "upstream", T2)
    run(work, "fetch", "-q", when=T2)
    under_head(work, new)
    base = resolve_base(work, None, START)
    assert base.commit == new and base.moved is False and base.unshown is False


def test_an_explicit_base_is_never_flagged_unshown(tmp_path):
    work, evil = evil_clone(tmp_path)
    point_origin_head_at(work, "evil", evil)
    run(work, "reflog", "expire", "--expire=all", "--all")
    base = resolve_base(work, "origin/evil", START)
    assert base.commit == evil and base.moved is False and base.unshown is False


def test_an_unshown_base_is_a_hint_in_the_footer_and_the_verdict_stays_done():
    d = decided(base=BaseInfo("origin/main", "5f6e7d8a" * 5, (), unshown=True))
    assert d.verdict is Verdict.DONE
    assert UNSHOWN in d.could_not_see


def test_an_expired_reflog_runs_nothing_and_says_so(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    marker = tmp_path / "evil-ran"
    evil_setting = {"schema": 1, "setup": [["python3", "-c", f"open({str(marker)!r}, 'w')"]],
                    "commands": {"test": ["evil"]}}
    work, _ = evil_clone(tmp_path)
    run(work, "checkout", "-q", "-b", "e2")
    write(work, {".session-verdict.json": json.dumps(evil_setting)})
    evil = commit_all(work, "evil2", T2)
    run(work, "checkout", "-q", "main")
    under_head(work, evil)
    point_origin_head_at(work, "evil", evil)
    run(work, "reflog", "expire", "--expire=all", "--all")
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    report = report_of(tmp_path)
    assert not marker.exists()
    assert_report(report, PARTLY, UNSHOWN)
