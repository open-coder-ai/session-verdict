"""Review group E: the report says where the base came from, and a default base is never called independent."""
import dataclasses
import json
import re

import pytest
from gitfix import commit_all, fetched, no_recovery, run, sha, write
from htmltext import report_text
from test_cli import SETTING, SID, done_session, state
from test_review_b_base import clone, isolated, under_head  # noqa: F401
from test_verdict import run as decided

from session_verdict.cli import main
from session_verdict.gitrepo import BaseInfo, resolve_base
from session_verdict.model import Verdict

T1 = "2026-12-01T09:00:00Z"
T2 = "2026-12-01T10:00:00Z"
LINE = ("The agent could change where the check started. So the project's own settings were not read from there. For an independent check, pass `--base <sha>`, a commit taken before the session. Affects: every re-run.")


def with_remote(tmp_path):
    """A clone whose origin/main holds the setting, with one agent commit on top; return (clone, base sha)."""
    work, base, _ = clone(tmp_path, files={"app.py": "x = 1\n", ".session-verdict.json": json.dumps(SETTING)})
    return work, base


def report_of(tmp_path):
    """The report the last check wrote, on one line per paragraph."""
    return " ".join(report_text(state(tmp_path).joinpath("session-verdict-report.html")).split())


def test_the_agent_repointing_origin_main_is_named_not_independent_and_a_passed_sha_is_not(tmp_path):
    work, good = with_remote(tmp_path)
    run(work, "checkout", "-q", "-b", "evil", good)
    write(work, {".session-verdict.json": json.dumps({"schema": 1, "commands": {"test": ["evil"]}})})
    evil = commit_all(work, "evil", T2)
    run(work, "checkout", "-q", "main")
    under_head(work, evil)
    run(work, "update-ref", "refs/remotes/origin/main", evil)
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    default = report_of(tmp_path)
    assert re.search(r"base origin/main @ [0-9a-f]{7} \(from `origin/HEAD`, not independent\) \|", default)
    assert LINE in default
    assert main(["check", "--session", SID, "--repo", str(work), "--base", good]) == 0
    given = report_of(tmp_path)
    assert re.search(r"\| base [0-9a-f]{7} \(from `--base`\) \|", given)
    assert "not independent" not in given and "a base the agent could change" not in given


def test_the_two_footer_wordings_are_exact(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    work, _ = with_remote(tmp_path)
    fetched(work, T1)
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work), "--base", "origin/main"]) == 0
    assert re.search(r"\| base origin/main @ [0-9a-f]{7} \(from `--base` origin/main, which the agent could change, not "
                     r"independent\) \| run outside the session ", report_of(tmp_path))
    assert main(["check", "--session", SID, "--repo", str(work), "--base", sha(work, "origin/main")]) == 0
    assert re.search(r"\| base [0-9a-f]{7} \(from `--base`\) \| run independently ", report_of(tmp_path))
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    assert re.search(r"\| base origin/main @ [0-9a-f]{7} \(from `origin/HEAD`, not independent\) \| run outside the session ",
                     report_of(tmp_path))


def test_the_default_base_note_does_not_lower_partly_done(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    work, _ = with_remote(tmp_path)
    fetched(work, T1)
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert report.startswith("# Session verdict: Partly done\n")
    assert LINE in report_of(tmp_path)
    assert "## Needs your attention" not in report


def test_the_note_is_a_could_not_see_line_with_no_claim_lowered():
    d = decided(base=dataclasses.replace(resolve_stub(), independent=False), base_chosen="origin/HEAD")
    assert LINE in d.could_not_see and d.verdict is not Verdict.CANT_TELL
    assert LINE not in decided(base=resolve_stub(), base_chosen="--base").could_not_see


def resolve_stub():
    """A base with a commit and no problems."""
    return BaseInfo("origin/main", "5f6e7d8a" * 5, (), independent=True)


def test_a_default_base_that_is_not_an_ancestor_of_head_is_refused(tmp_path):
    work, base, _ = clone(tmp_path)
    run(work, "checkout", "-q", "-b", "side", base)
    write(work, {"s.txt": "s\n"})
    side = commit_all(work, "side", T2)
    run(work, "checkout", "-q", "main")
    run(work, "update-ref", "refs/remotes/origin/main", side)
    refused = resolve_base(work, None, None)
    assert refused.commit is None and refused.ref is None
    assert refused.problems == (("origin/HEAD names origin/main, which is not an ancestor of HEAD, so it was not "
                                 "used as the base"),)
    assert resolve_base(work, "origin/main", None).commit == side


@pytest.mark.parametrize("length", [7, 12, 40])
def test_a_commit_id_is_accepted_as_the_base(tmp_path, length):
    work, base, _ = clone(tmp_path)
    got = resolve_base(work, base[:length], None)
    assert got.commit == base and got.ref is None and got.problems == ()


def test_a_commit_id_base_is_shown_as_the_short_id_alone(tmp_path):
    work, base = with_remote(tmp_path)
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work), "--base", base]) == 0
    assert f"| base {base[:7]} (from `--base`) |" in report_of(tmp_path)


# fix round 1


def test_the_note_shows_when_origin_head_was_refused_and_not_when_it_is_unset(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    work, _, head = clone(tmp_path)
    run(work, "update-ref", "refs/remotes/origin/main", head)  # the same commit as HEAD: refused
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    refused = report_of(tmp_path)
    assert "which is the same commit as HEAD" in refused and LINE in refused
    run(work, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    assert main(["check", "--session", SID, "--repo", str(work)]) == 0
    unset = report_of(tmp_path)
    assert "origin/HEAD is not set" in unset and LINE not in unset


def test_a_base_that_is_a_tree_id_is_not_printed_with_at_none(tmp_path):
    work, _, _ = clone(tmp_path)
    tree = run(work, "rev-parse", "HEAD^{tree}").strip()
    done_session(tmp_path, work)
    assert main(["check", "--session", SID, "--repo", str(work), "--base", tree]) == 0
    report = report_of(tmp_path)
    assert "| base none (from `--base`, not used) |" in report and "@ none" not in report


def test_a_hex_looking_branch_name_is_refused_not_read_as_a_ref(tmp_path):
    """SV-FIX-BASE: a branch named like the commit's own short id is a name the agent could have made, so the id is
    never read through it: the base is refused with the ref named, and the full id still works."""
    work, base, _ = clone(tmp_path)
    name = base[:7]  # a branch named like the commit's own short id
    run(work, "branch", name, base)
    got = resolve_base(work, name, None)
    assert got.commit is None and not got.independent and f"refs/heads/{name}" in got.problems[0]
    full = resolve_base(work, base, None)
    assert full.commit == base and full.independent
