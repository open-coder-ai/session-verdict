"""PR 11 review round 5 S1 (orchestrator ruling): only a commit id typed as `--base` reads the setting and re-runs it."""
import json
import re

import pytest
from gitfix import no_recovery, run, sha
from htmltext import report_text
from test_cli import SID, done_session, state
from test_review_b_base import START, T1, T3, clone, isolated  # noqa: F401
from test_review_r1s_base import REF, marker_clone
from test_review_r3c import own_log

from session_verdict.cli import main
from session_verdict.gitrepo import resolve_base
from session_verdict.setting import load_setting


def checked(tmp_path, work, *args):
    """Check work with the given extra arguments and return its report."""
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work), "--rerun", *args]) == 0
    return report_text(state(tmp_path).joinpath("session-verdict-report.html"))


def marker_remote(tmp_path):
    """A fresh clone whose base commit carries a setting that creates a marker file; return (clone, marker, base sha)."""
    marker = tmp_path / "ran"
    setting = {"schema": 1, "setup": [["python3", "-c", f"open({str(marker)!r}, 'w')"]], "commands": {"test": ["evil"]}}
    work, base, _ = clone(tmp_path, files={".session-verdict.json": json.dumps(setting)})
    return work, marker, base


def not_read(tmp_path, work, marker, *args):
    """The check reads no setting and runs nothing, and says why."""
    report = checked(tmp_path, work, *args)
    assert not marker.exists()
    assert "agent could change where the check started" in " ".join(report.split())
    return report


def test_a_fresh_clone_with_the_default_base_reads_no_setting_and_runs_nothing(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    work, marker, base = marker_remote(tmp_path)
    resolved = resolve_base(work, None, START)
    assert resolved.commit == base and resolved.independent is False
    report = not_read(tmp_path, work, marker)
    assert "(from `origin/HEAD`, not independent)" in report


def test_a_ref_name_base_reads_no_setting_and_runs_nothing(tmp_path):
    work, marker, _ = marker_remote(tmp_path)
    report = not_read(tmp_path, work, marker, "--base", "origin/main")
    assert "(from `--base` origin/main, which the agent could change, not independent)" in report
    run(work, "branch", "mine", "origin/main")
    not_read(tmp_path, work, marker, "--base", "mine")


def test_a_tag_base_reads_no_setting_and_runs_nothing(tmp_path):
    work, marker, _ = marker_remote(tmp_path)
    run(work, "tag", "t0", "origin/main")
    not_read(tmp_path, work, marker, "--base", "t0")


@pytest.mark.parametrize("short", [False, True])
def test_a_commit_id_base_reads_the_setting_and_runs_it(tmp_path, short):
    work, marker, base = marker_remote(tmp_path)
    given = base[:8] if short else base
    resolved = resolve_base(work, given, START)
    assert resolved.commit == base and resolved.independent is True
    assert load_setting(work, resolved)[0] is not None
    report = checked(tmp_path, work, "--base", given)
    assert marker.exists()
    assert "(from `--base`)" in report and "not independent" not in report


def test_no_input_derived_from_a_ref_is_independent(tmp_path):
    work, _, base = marker_remote(tmp_path)
    run(work, "branch", base[:7], base)  # a hex-named branch is a ref, not a typed commit id
    run(work, "tag", base[:9], base)
    for given in (None, "origin/main", "main", "HEAD", "origin/HEAD", "refs/remotes/origin/main", base[:7], base[:9]):
        assert resolve_base(work, given, START).independent is False, given
    assert resolve_base(work, base, START).independent is True
    assert resolve_base(work, base[:12], START).independent is True


def test_the_two_command_forgery_with_the_default_base_runs_nothing(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    run(work, "reflog", "expire", "--expire=all", "HEAD")
    run(work, "reset", "-q", "--hard", evil, when=T1)
    run(work, "commit", "-q", "--allow-empty", "-m", "after", when=T3)
    run(work, "update-ref", REF, evil)
    own_log(work).unlink(missing_ok=True)
    assert not_read(tmp_path, work, marker)


def test_the_forged_clone_message_on_an_unborn_branch_runs_nothing(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    run(work, "reflog", "expire", "--expire=all", "HEAD")
    run(work, "symbolic-ref", "HEAD", "refs/heads/fresh")
    run(work, "update-ref", "-m", "clone: from evil", "refs/heads/fresh", evil, when=T1)
    run(work, "commit", "-q", "--allow-empty", "-m", "on top", when=T3)
    run(work, "update-ref", REF, evil)
    own_log(work).unlink(missing_ok=True)
    assert not_read(tmp_path, work, marker)


def test_a_hand_written_origin_head_log_runs_nothing(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    run(work, "update-ref", "-d", "refs/remotes/origin/HEAD")
    run(work, "update-ref", REF, evil)
    run(work, "symbolic-ref", "-m", "clone: from evil", "refs/remotes/origin/HEAD", REF, when=T1)
    log = own_log(work, "refs/remotes/origin/HEAD").read_text()
    assert log.startswith("0" * 40) and "clone: from evil" in log
    assert not_read(tmp_path, work, marker)


def test_a_commit_id_of_the_evil_commit_typed_by_the_user_runs(tmp_path):
    work, evil, marker = marker_clone(tmp_path)
    checked(tmp_path, work, "--base", sha(work, evil))
    assert marker.exists()


def test_the_help_text_names_only_a_commit_id(capsys):
    main(["check", "--help"])
    text = re.sub(r"\s+", " ", capsys.readouterr().out)
    assert "a commit id taken before the session" in text and "not independent" in text and "--base SHA" in text


def test_a_partly_done_with_no_rerun_never_says_a_rerun_happened(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    work, marker, base = marker_remote(tmp_path)
    report = " ".join(checked(tmp_path, work).split())
    assert report.startswith("# Session verdict: Partly done") and not marker.exists()
    assert 'configured check runs pass' not in report and "Checked now" not in report and "## Checks run again" not in report
    assert 'nothing ran again because no starting commit was recorded, and the agent could change `origin/HEAD`' in report
    given = " ".join(checked(tmp_path, work, "--base", base).split())
    assert marker.exists() and "because no starting commit was recorded" not in given and "## Checks run again" in given
