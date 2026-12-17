"""Tests for unattributed changes: the start, what explains a hunk, and what comes after the last check."""

import json
import re
import subprocess
from collections import Counter
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, run, write

from session_verdict import attribution as attribution_module
from session_verdict.attribution import _DATA, Attribution, _moved_paths, _role, attribute, is_writer
from session_verdict.claude_code import _edit_detail
from session_verdict.gitrepo import Hunk
from session_verdict.model import Actor, AgentInfo, Capture, Event, Kind, Source, Status, Timeline

T0 = "2026-12-01T09:00:00Z"
T1 = "2026-12-01T10:00:00Z"
T2 = "2026-12-01T11:00:00Z"
T3 = "2026-12-01T12:00:00Z"
T4 = "2026-12-01T13:00:00Z"
FILES = {"shop/pricing.py": "a = 1\nb = 2\n", "tests/test_pricing.py": "x = 1\n", "shop/other.py": "o = 1\n"}


def ev(seq, kind, detail, agent="main", when=T2, status=Status.COMPLETED):
    """An event of the given agent."""
    actor = Actor.MAIN if agent == "main" else Actor.SUBAGENT
    return Event(seq, when, kind, "s", agent, None, actor, Source("s.jsonl", seq), status, Capture.FULL, f"t{seq}",
                 "Edit", detail)


def edit(seq, path, old, new, **kw):
    """An EDIT event with old and new text."""
    return ev(seq, Kind.EDIT, {"path": str(path), "tool": "Edit", "old": old, "new": new, "create": False,
                               "hunks": None}, **kw)


def shell(seq, command, cwd, **kw):
    """A SHELL event."""
    return ev(seq, Kind.SHELL, {"command": command, "cwd": str(cwd)}, **kw)


def timeline(repo, events, first=T1, linked=True):
    """A timeline with a main agent and a subagent "sub" whose link is given."""
    agents = {
        "main": AgentInfo("main", None, Actor.MAIN, True, True, None, "", "s.jsonl"),
        "sub": AgentInfo("sub", "main", Actor.SUBAGENT, linked, True, 1, "", "sub.jsonl"),
    }
    return Timeline("s", str(repo), None, events, agents, [], {}, first, 0)


@pytest.fixture
def repo(tmp_path):
    """A repo whose only commit was made before the session started."""
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    return path


def test_hand_edit_unattributed(repo):  # ac15
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n", "tests/test_pricing.py": "x = 2\n"})
    a = attribute(repo, timeline(repo, []), None)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py", "tests/test_pricing.py"]
    assert a.start is not None and a.gaps == ()
    assert isinstance(a, Attribution)


def test_agent_edit_explains_hunk(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n", "shop/other.py": "o = 1\nn = 5\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3  ")]
    a = attribute(repo, timeline(repo, events), None)
    assert [h.path for h in a.unattributed] == ["shop/other.py"]


def test_near_miss_text_is_unattributed(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 4")]
    assert [h.path for h in attribute(repo, timeline(repo, events), None).unattributed] == ["shop/pricing.py"]


def test_added_lines_may_come_from_several_edits_on_the_path(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\nc = 4\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3"), edit(2, repo / "shop/pricing.py", "", "c = 4")]
    assert attribute(repo, timeline(repo, events), None).unattributed == ()


def test_edit_on_another_path_does_not_explain(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [edit(1, repo / "shop/other.py", "b = 2", "b = 3")]
    assert len(attribute(repo, timeline(repo, events), None).unattributed) == 1


def test_recorded_patch_lines_explain(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    hunk = {"old_start": 2, "old_lines": 1, "new_start": 2, "new_lines": 1, "lines": ["-b = 2", "+b = 3"]}
    event = ev(1, Kind.EDIT, {"path": str(repo / "shop/pricing.py"), "tool": "Edit", "old": None, "new": None,
                              "create": False, "hunks": [hunk]})
    assert attribute(repo, timeline(repo, [event]), None).unattributed == ()


def test_removal_only_hunk_uses_removed_lines(repo):
    write(repo, {"shop/pricing.py": "a = 1\n"})
    good = [edit(1, repo / "shop/pricing.py", "b = 2\n", "")]
    assert attribute(repo, timeline(repo, good), None).unattributed == ()
    bad = [edit(1, repo / "shop/pricing.py", "b = 9\n", "")]
    assert len(attribute(repo, timeline(repo, bad), None).unattributed) == 1


def test_subagent_edit_counts_only_when_linked(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", agent="sub")]
    assert attribute(repo, timeline(repo, events), None).unattributed == ()
    assert len(attribute(repo, timeline(repo, events, linked=False), None).unattributed) == 1


def test_failed_edit_does_not_explain(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", status=Status.FAILED)]
    assert len(attribute(repo, timeline(repo, events), None).unattributed) == 1


def test_shell_write_explains_exact_path_only(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n", "shop/other.py": "o = 9\n", "new.txt": "n\n"})
    events = [shell(1, "sed -i s/2/3/ shop/pricing.py && echo n > new.txt", repo),
              shell(2, "echo x > shop/other.py.bak", repo), shell(3, "echo y > pricing.py.new", repo / "shop")]
    a = attribute(repo, timeline(repo, events), None)
    assert [h.path for h in a.unattributed] == ["shop/other.py"]


def test_binary_hunk_explained_by_any_edit_on_path(repo):
    (repo / "blob.bin").write_bytes(b"\x00\x01")
    assert [h.path for h in attribute(repo, timeline(repo, []), None).unattributed] == ["blob.bin"]
    events = [shell(1, "cp /x/blob.bin blob.bin", repo)]
    assert attribute(repo, timeline(repo, events), None).unattributed == ()


def test_earlier_branch_work_not_reported(tmp_path):  # start from reflog at session start
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    write(path, {"shop/other.py": "o = 2\n"})
    earlier = commit_all(path, "branch work", T1)
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    a = attribute(path, timeline(path, [], first=T2), None)
    assert a.start == earlier
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_after_last_check_uncommitted_or_later_commit(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(path, "early hand commit", T2)
    write(path, {"tests/test_pricing.py": "x = 2\n"})
    commit_all(path, "late hand commit", T4)
    write(path, {"shop/other.py": "o = 2\n"})
    a = attribute(path, timeline(path, [], first=T1), T3)
    assert [h.path for h in a.unattributed] == ["shop/other.py", "shop/pricing.py", "tests/test_pricing.py"]
    assert a.after_last_check == ("shop/other.py", "tests/test_pricing.py")
    assert attribute(path, timeline(path, [], first=T1), None).after_last_check == (
        "shop/other.py", "shop/pricing.py", "tests/test_pricing.py")
    assert attribute(path, timeline(path, [], first=T1), T4).after_last_check == ("shop/other.py",)


def test_agent_explained_change_is_never_after_last_check(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3")]
    assert attribute(repo, timeline(repo, events), T0).after_last_check == ()


def test_incoming_changes_move_the_start(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    run(path, "checkout", "-q", "-b", "other")
    write(path, {"shop/other.py": "o = 2\n"})
    incoming = commit_all(path, "incoming", T2)
    run(path, "checkout", "-q", "main")
    run(path, "merge", "-q", "other", when=T3)
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [shell(1, "git merge other", path, when=T2), edit(2, path / "tests/test_pricing.py", "", "", when=T4)]
    a = attribute(path, timeline(path, events, first=T1), None)
    assert a.start == incoming
    assert [g.code for g in a.gaps] == ["incoming_changes_not_attributed"]
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]
    plain = attribute(path, timeline(path, [], first=T1), None)
    assert [h.path for h in plain.unattributed] == ["shop/other.py", "shop/pricing.py"] and plain.gaps == ()


def test_incoming_command_as_last_event(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    events = [shell(1, "git pull --rebase", path, when=T2)]
    a = attribute(path, timeline(path, events, first=T1), None)
    assert [g.code for g in a.gaps] == ["incoming_changes_not_attributed"]


@pytest.mark.parametrize("sub", ["pull", "merge", "rebase", "cherry-pick", "am"])
def test_every_incoming_subcommand_is_followed(tmp_path, sub):
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    events = [shell(1, f"git {sub} x", path, when=T2)]
    assert [g.code for g in attribute(path, timeline(path, events, first=T1), None).gaps] == [
        "incoming_changes_not_attributed"]


def test_other_git_commands_do_not_move_the_start(repo):
    events = [shell(1, "git status && git log", repo)]
    assert attribute(repo, timeline(repo, events), None).gaps == ()


def test_incoming_data_entries():
    assert _DATA["incoming_git"] == ["pull", "merge", "rebase", "cherry-pick", "am"]
    json.dumps(_DATA)


def test_no_reflog_entry_uses_merge_base(tmp_path):
    path = tmp_path / "repo"
    base = make_repo(path, FILES, when=T1)
    run(path, "checkout", "-q", "-b", "work")
    write(path, {"shop/other.py": "o = 2\n"})
    commit_all(path, "branch", T2)
    a = attribute(path, timeline(path, [], first=T0), None, base=base)
    assert a.start == base
    assert [g.code for g in a.gaps] == ["start_from_merge_base"]
    assert [h.path for h in a.unattributed] == ["shop/other.py"]


def test_no_reflog_entry_and_no_base_reports_no_start(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    a = attribute(repo, timeline(repo, [], first="2020-01-01T00:00:00Z"), None)
    assert a.start is None and a.unattributed == () and a.after_last_check == ()
    assert [g.code for g in a.gaps] == ["start_not_found"]


def test_no_first_timestamp_and_unknown_base_report_no_start(repo):
    assert attribute(repo, timeline(repo, [], first=None), None).start is None
    a = attribute(repo, timeline(repo, [], first="2020-01-01T00:00:00Z"), None, base="nope")
    assert a.start is None and [g.code for g in a.gaps] == ["start_not_found"]
    a = attribute(repo, timeline(repo, [], first="2020-01-01T00:00:00Z"), None, base="-x")
    assert a.start is None


def test_main_agent_write_create_with_empty_patch_explains_new_file(repo):
    content = "def f():\n    return 1\n"
    write(repo, {"shop/new.py": content})
    detail = _edit_detail("Write", {"file_path": str(repo / "shop/new.py"), "content": content},
                          {"type": "create", "structuredPatch": [], "originalFile": None})
    assert detail["hunks"] == []
    assert attribute(repo, timeline(repo, [ev(1, Kind.EDIT, detail)]), None).unattributed == ()


def test_mv_explains_source_and_destination(repo):
    run(repo, "mv", "shop/other.py", "shop/moved.py")
    (repo / "shop/other.py").unlink(missing_ok=True)
    assert attribute(repo, timeline(repo, [shell(1, "mv shop/other.py shop/moved.py", repo)]), None).unattributed == ()
    assert attribute(repo, timeline(repo, [shell(1, "mv shop/zzz.py shop/moved.py", repo)]), None).unattributed


def test_mv_into_directory(repo):
    (repo / "dest").mkdir()
    (repo / "shop/other.py").rename(repo / "dest/other.py")
    assert attribute(repo, timeline(repo, [shell(1, "mv shop/other.py dest", repo)]), None).unattributed == ()


def test_git_mv_and_git_rm_explain_their_operands(repo):
    run(repo, "mv", "shop/other.py", "shop/moved.py")
    run(repo, "rm", "-q", "tests/test_pricing.py")
    events = [shell(1, "git mv shop/other.py shop/moved.py", repo), shell(2, "git rm -q -- tests/test_pricing.py", repo)]
    assert attribute(repo, timeline(repo, events), None).unattributed == ()
    assert attribute(repo, timeline(repo, events[:1]), None).unattributed


def test_git_rm_directory_explains_files_under_it(repo):
    run(repo, "rm", "-rq", "shop")
    assert attribute(repo, timeline(repo, [shell(1, "git rm -r shop", repo)]), None).unattributed == ()


def test_move_and_git_path_data_entries():
    assert _DATA["move_commands"] == ["mv"] and _DATA["git_path_subcommands"] == ["mv", "rm"]


def _pull_repo(tmp_path):
    """A repo with a session starting after its only commit."""
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    return path


def test_pull_as_last_event_then_hand_commit_is_reported(tmp_path):
    path = _pull_repo(tmp_path)
    run(path, "checkout", "-q", "-b", "other")
    write(path, {"shop/other.py": "o = 2\n"})
    commit_all(path, "incoming", T2)
    run(path, "checkout", "-q", "main")
    run(path, "merge", "-q", "other", when=T2)
    pulled = run(path, "rev-parse", "HEAD").strip()
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(path, "hand", T4)
    events = [shell(1, "git pull --rebase && git push", path, when=T2)]
    a = attribute(path, timeline(path, events, first=T1), None)
    assert a.start == pulled
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_incoming_command_elsewhere_does_not_move_the_start(tmp_path):
    path = _pull_repo(tmp_path)
    start = run(path, "rev-parse", "HEAD").strip()
    for command in ("cd /elsewhere && git pull", "git -C /elsewhere merge x"):
        a = attribute(path, timeline(path, [shell(1, command, path, when=T2)], first=T1), None)
        assert a.start == start and a.gaps == ()


def test_incoming_command_in_unknown_place_keeps_start_and_adds_gap(tmp_path):
    path = _pull_repo(tmp_path)
    start = run(path, "rev-parse", "HEAD").strip()
    a = attribute(path, timeline(path, [shell(1, "git --git-dir=/x/.git pull", path, when=T2)], first=T1), None)
    assert a.start == start and [g.code for g in a.gaps] == ["incoming_changes_not_attributed"]


def test_noop_pull_keeps_start_and_adds_gap(tmp_path):
    path = _pull_repo(tmp_path)
    start = run(path, "rev-parse", "HEAD").strip()
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(path, "hand", T3)
    a = attribute(path, timeline(path, [shell(1, "git pull", path, when=T2)], first=T1), None)
    assert a.start == start and [g.code for g in a.gaps] == ["incoming_changes_not_attributed"]
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_deleting_a_line_next_to_an_agent_edit_is_unattributed(repo):
    write(repo, {"shop/pricing.py": "a = 5\n"})  # agent changed a, person also dropped b
    events = [edit(1, repo / "shop/pricing.py", "a = 1", "a = 5")]
    assert [h.path for h in attribute(repo, timeline(repo, events), None).unattributed] == ["shop/pricing.py"]
    both = [edit(1, repo / "shop/pricing.py", "a = 1\nb = 2", "a = 5")]
    assert attribute(repo, timeline(repo, both), None).unattributed == ()


def test_re_indent_is_unattributed(repo):
    write(repo, {"shop/pricing.py": "a = 1\n    b = 2\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 2")]
    assert attribute(repo, timeline(repo, events), None).unattributed
    good = [edit(1, repo / "shop/pricing.py", "b = 2", "    b = 2")]
    assert attribute(repo, timeline(repo, good), None).unattributed == ()


def test_duplicating_an_agent_line_is_unattributed(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 2\nn = 7\nn = 7\n"})
    events = [edit(1, repo / "shop/pricing.py", "", "n = 7")]
    assert attribute(repo, timeline(repo, events), None).unattributed
    twice = [edit(1, repo / "shop/pricing.py", "", "n = 7\nn = 7")]
    assert attribute(repo, timeline(repo, twice), None).unattributed == ()


def test_git_place_follows_dash_c():
    from session_verdict.stale import git_place
    assert git_place(("git", "pull"), "/r") == "/r"
    assert git_place(("git", "-C", "/e", "pull"), "/r") == "/e"
    assert git_place(("git", "-C", "sub", "pull"), "/r") == "/r/sub"
    assert git_place(("git", "--git-dir=/x", "pull"), "/r") is None


def test_replace_all_edit_explains_every_occurrence(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, {"p.py": "a = 1\na = 1\na = 1\nz = 0\n"}, when=T0)
    write(path, {"p.py": "a = 9\na = 9\na = 9\nz = 0\n"})
    detail = {"path": str(path / "p.py"), "tool": "Edit", "old": "a = 1", "new": "a = 9", "create": False,
              "hunks": None, "replace_all": True}
    assert attribute(path, timeline(path, [ev(1, Kind.EDIT, detail)]), None).unattributed == ()
    single = ev(1, Kind.EDIT, {**detail, "replace_all": False})
    assert attribute(path, timeline(path, [single]), None).unattributed


def test_edit_detail_records_replace_all():
    base = {"file_path": "/r/a.py", "old_string": "x", "new_string": "y"}
    assert _edit_detail("Edit", {**base, "replace_all": True}, {})["replace_all"] is True
    assert _edit_detail("Edit", base, {"replaceAll": True})["replace_all"] is True
    assert _edit_detail("Edit", {**base, "replace_all": False}, {})["replace_all"] is False


def _hand_edit_beside_move(repo, command):
    """Run a move, then a person's edit to a file already in the destination folder; return the unattributed paths."""
    write(repo, {"tests/test_pricing.py": "x = 2\n"})
    a = attribute(repo, timeline(repo, [shell(1, command, repo)]), None)
    return [h.path for h in a.unattributed]


@pytest.mark.parametrize("command", ["mv shop/other.py tests", "mv shop/other.py tests/", "mv -t tests shop/other.py",
                                     "git mv shop/other.py tests/"])
def test_move_into_a_folder_explains_only_the_moved_file(repo, command):
    (repo / "shop/other.py").rename(repo / "tests/other.py")
    assert _hand_edit_beside_move(repo, command) == ["tests/test_pricing.py"]


def test_move_rename_of_a_folder_explains_files_under_it(repo):
    (repo / "shop").rename(repo / "store")
    a = attribute(repo, timeline(repo, [shell(1, "mv shop store", repo)]), None)
    assert a.unattributed == ()


def _pull_setup(tmp_path, merged_at):
    """main at c0, branch other with one commit, merged into main (fast-forward) at merged_at."""
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    run(path, "checkout", "-q", "-b", "other")
    write(path, {"shop/other.py": "o = 2\n"})
    incoming = commit_all(path, "incoming", T1)
    run(path, "checkout", "-q", "main")
    run(path, "merge", "-q", "other", when=merged_at)
    return path, incoming


def test_a_later_noop_pull_does_not_undo_an_earlier_one(tmp_path):
    path, incoming = _pull_setup(tmp_path, "2026-12-01T11:00:01Z")
    events = [shell(1, "git pull", path, when=T2), shell(2, "git pull", path, when=T3)]
    a = attribute(path, timeline(path, events, first=T0), None)
    assert a.start == incoming and a.unattributed == ()


def test_next_event_before_the_pull_wrote_its_entry(tmp_path):
    path, incoming = _pull_setup(tmp_path, "2026-12-01T11:00:01Z")
    events = [shell(1, "git pull", path, when=T2), shell(2, "ls", path, when="2026-12-01T11:00:00.300Z")]
    a = attribute(path, timeline(path, events, first=T0), None)
    assert a.start == incoming and a.unattributed == ()


def test_conflicted_merge_is_concluded_by_a_merge_commit(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    run(path, "checkout", "-q", "-b", "other")
    write(path, {"shop/pricing.py": "a = 1\nb = 7\n"})
    commit_all(path, "theirs", T1)
    run(path, "checkout", "-q", "main")
    write(path, {"shop/pricing.py": "a = 1\nb = 8\n"})
    commit_all(path, "ours", T1)
    with pytest.raises(subprocess.CalledProcessError):
        run(path, "merge", "-q", "other", when=T2)
    write(path, {"shop/pricing.py": "a = 1\nb = 9\n"})
    run(path, "add", "-A")
    run(path, "commit", "-q", "-m", "resolved", when="2026-12-01T11:30:00Z")
    merged = run(path, "rev-parse", "HEAD").strip()
    events = [shell(1, "git merge other", path, when=T2), shell(2, "git commit", path, when="2026-12-01T11:30:00Z")]
    a = attribute(path, timeline(path, events, first=T1), None)
    assert a.start == merged and a.unattributed == ()


def test_agent_commit_after_a_pull_is_still_reported(tmp_path):
    path, incoming = _pull_setup(tmp_path, "2026-12-01T11:00:01Z")
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(path, "agent commit", T3)
    a = attribute(path, timeline(path, [shell(1, "git pull", path, when=T2)], first=T0), None)
    assert a.start == incoming and [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_incoming_reflog_operations_data():
    assert _DATA["incoming_reflog_operations"] == ["pull", "merge", "rebase", "cherry-pick", "am", "commit (merge)"]


def test_unknown_cwd_for_an_incoming_command_keeps_start_and_adds_gap(tmp_path):
    path, _ = _pull_setup(tmp_path, "2026-12-01T11:00:01Z")
    start = run(path, "rev-parse", "main~0").strip()
    tl = timeline(path, [ev(1, Kind.SHELL, {"command": "git pull"}, when=T2)], first=T0)
    tl.cwd = None
    a = attribute(path, tl, None)
    assert [g.code for g in a.gaps] == ["incoming_changes_not_attributed"]
    assert a.start != start and a.start is not None
    assert [h.path for h in a.unattributed] == ["shop/other.py"]


def test_not_a_git_folder_gives_a_gap_not_an_error(tmp_path):
    a = attribute(tmp_path, timeline(tmp_path, []), None)
    assert a.start is None and a.unattributed == () and [g.code for g in a.gaps] == ["start_not_found"]


def _tool(name, path, **tool_input):
    """A subagent EDIT event built by the real detail builder, from the tool input alone."""
    detail = _edit_detail(name, {"file_path": str(path), **tool_input}, {})
    return ev(1, Kind.EDIT, detail, agent="sub")


def test_subagent_write_over_an_existing_file_explains_its_removals(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, {"old.py": "x = 1\ny = 2\n"}, when=T0)
    write(path, {"old.py": "z = 1\n"})
    a = attribute(path, timeline(path, [_tool("Write", path / "old.py", content="z = 1\n")]), None)
    assert a.unattributed == ()
    other = _tool("Write", path / "old.py", content="w = 1\n")
    assert attribute(path, timeline(path, [other]), None).unattributed


def test_subagent_edit_starting_mid_line_explains_the_indented_line(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, {"f.py": "def f():\n    return 1\n"}, when=T0)
    write(path, {"f.py": "def f():\n    return 2\n"})
    good = _tool("Edit", path / "f.py", old_string="return 1", new_string="return 2")
    assert attribute(path, timeline(path, [good]), None).unattributed == ()
    wrong = _tool("Edit", path / "f.py", old_string="return 1", new_string="return 3")
    assert attribute(path, timeline(path, [wrong]), None).unattributed


def test_only_the_first_line_of_an_edit_string_ignores_indentation(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, {"f.py": "def f():\n    a = 1\n    b = 1\n"}, when=T0)
    write(path, {"f.py": "def f():\n    a = 2\n    b = 2\n"})
    edit_ = _tool("Edit", path / "f.py", old_string="a = 1\nb = 1", new_string="a = 2\nb = 2")
    assert attribute(path, timeline(path, [edit_]), None).unattributed
    full = _tool("Edit", path / "f.py", old_string="a = 1\n    b = 1", new_string="a = 2\n    b = 2")
    assert attribute(path, timeline(path, [full]), None).unattributed == ()


def test_a_re_indent_stays_unattributed_with_the_real_detail(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, {"f.py": "a = 1\nb = 2\n"}, when=T0)
    write(path, {"f.py": "a = 1\n    b = 2\n"})
    same = _tool("Edit", path / "f.py", old_string="b = 2", new_string="b = 2")
    assert attribute(path, timeline(path, [same]), None).unattributed


def test_edit_detail_reads_replace_all_per_multiedit_item_and_string_starts():
    items = [{"old_string": "a", "new_string": "b"}, {"old_string": "c\nd", "new_string": "e", "replace_all": True}]
    detail = _edit_detail("MultiEdit", {"file_path": "/r/f", "edits": items}, {})
    assert detail["replace_all"] is True
    assert detail["old_starts"] == ["a", "c"] and detail["new_starts"] == ["b", "e"]
    items[1]["replace_all"] = False
    assert _edit_detail("MultiEdit", {"file_path": "/r/f", "edits": items}, {})["replace_all"] is False


def _up_and_side(path, merge_up=True):
    """main plus branch up (a change to shop/other.py) and branch side (a README), all made at T0; up merged at T2."""
    make_repo(path, FILES, when=T0)
    run(path, "checkout", "-q", "-b", "up")
    write(path, {"shop/other.py": "o = 2\n"})
    commit_all(path, "up", T0)
    run(path, "checkout", "-q", "-b", "side", "main")
    write(path, {"README": "r\n"})
    commit_all(path, "side", T0)
    run(path, "checkout", "-q", "main")
    if merge_up:
        run(path, "merge", "-q", "--ff-only", "up", when=T2)
    return run(path, "rev-parse", "HEAD").strip()


@pytest.mark.parametrize("later", ["merge", "rebase"])
def test_a_persons_later_merge_or_rebase_does_not_hide_their_hand_commit(tmp_path, later):  # P1, P1b
    path = tmp_path / "repo"
    pulled = _up_and_side(path)
    write(path, {"tests/test_pricing.py": "x = 99\n"})
    commit_all(path, "person", T3)
    if later == "merge":
        run(path, "merge", "-q", "--no-edit", "side", when=T4)
    else:
        run(path, "rebase", "-q", "side", when=T4)
    a = attribute(path, timeline(path, [shell(1, "git pull", path, when=T2)], first=T0), None)
    assert a.start == pulled
    assert [h.path for h in a.unattributed] == ["README", "tests/test_pricing.py"]


def test_an_agent_rebase_run_ends_at_its_finish_entry(tmp_path):
    path = tmp_path / "repo"
    _up_and_side(path, merge_up=False)
    run(path, "rebase", "-q", "side", when="2026-12-01T11:00:03Z")
    finished = run(path, "rev-parse", "HEAD").strip()
    a = attribute(path, timeline(path, [shell(1, "git pull --rebase", path, when=T2)], first=T0), None)
    assert a.start == finished
    assert "incoming_changes_not_attributed" in [g.code for g in a.gaps]


def test_rebase_data_entries():
    assert (_DATA["rebase_run_start"], _DATA["rebase_run_finish"], _DATA["session_end_grace_seconds"]) == (
        "(start)", "(finish)", 60)


def _moved_fixture(tmp_path):
    """A repo with a moved-away file and a person's edit to another file in the destination folder."""
    path = tmp_path / "repo"
    make_repo(path, {"shop/old.py": "x = 1\n", "tests/t.py": "t = 1\n"}, when=T0)
    (path / "shop/old.py").rename(path / "tests/old.py")
    write(path, {"tests/t.py": "t = 2\n"})
    return path


def test_move_then_removal_of_the_moved_file_does_not_explain_the_folder(tmp_path):  # P3
    path = _moved_fixture(tmp_path)
    (path / "tests/old.py").unlink()
    events = [shell(1, "mv shop/old.py tests/", path), shell(2, "rm tests/old.py", path)]
    assert [h.path for h in attribute(path, timeline(path, events), None).unattributed] == ["tests/t.py"]


def test_chain_of_moves_is_handled_one_move_at_a_time(tmp_path):  # P3b
    path = _moved_fixture(tmp_path)
    (path / "tests/old.py").rename(path / "tests/new.py")
    events = [shell(1, "mv shop/old.py tests", path), shell(2, "mv tests/old.py tests/new.py", path)]
    assert [h.path for h in attribute(path, timeline(path, events), None).unattributed] == ["tests/t.py"]


def test_folder_move_explains_contents_removed_from_the_source(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, {"pkg/pkg/a.py": "a = 1\n", "pkg/b.py": "b = 1\n", "lib/keep.py": "k = 1\n"}, when=T0)
    (path / "pkg").rename(path / "lib/pkg")
    assert attribute(path, timeline(path, [shell(1, "mv pkg lib", path)]), None).unattributed == ()
    write(path, {"lib/pkg/new.py": "n = 1\n"})
    assert [h.path for h in attribute(path, timeline(path, [shell(1, "mv pkg lib", path)]), None).unattributed] == [
        "lib/pkg/new.py"]



def _indent_case(tmp_path, new_text, old_string, new_string):
    """Unattributed paths when a person's version of an agent's one-line subagent Edit is new_text."""
    path = tmp_path / "repo"
    make_repo(path, {"src/f.py": "def f():\n    if c:\n        return 1\n    return 0\n"}, when=T0)
    write(path, {"src/f.py": new_text})
    event = _tool("Edit", path / "src/f.py", old_string=old_string, new_string=new_string)
    return [h.path for h in attribute(path, timeline(path, [event]), None).unattributed]


EXACT = "def f():\n    if c:\n        return 1\n    return 2\n"
INTO_BLOCK = "def f():\n    if c:\n        return 1\n        return 2\n"
DEDENTED = "def f():\n    if c:\n        return 1\nreturn 2\n"


def test_first_line_indent_exception_needs_the_same_indent_on_both_sides(tmp_path):  # P2a-d
    assert _indent_case(tmp_path / "a", EXACT, "return 0", "return 2") == []
    assert _indent_case(tmp_path / "b", INTO_BLOCK, "return 0", "return 2") == ["src/f.py"]
    assert _indent_case(tmp_path / "c", INTO_BLOCK, "    return 0", "    return 2") == ["src/f.py"]
    assert _indent_case(tmp_path / "d", DEDENTED, "return 0", "return 2") == ["src/f.py"]


def test_main_agent_patch_has_no_indent_leniency(tmp_path):  # P2e
    path = tmp_path / "repo"
    make_repo(path, {"src/f.py": "def f():\n    if c:\n        return 1\n    return 0\n"}, when=T0)
    write(path, {"src/f.py": INTO_BLOCK})
    detail = {"path": str(path / "src/f.py"), "tool": "Edit", "old": "return 0", "new": "return 2", "create": False,
              "hunks": [{"lines": ["-    return 0", "+    return 2"]}], "replace_all": False,
              "old_starts": ["return 0"], "new_starts": ["return 2"]}
    assert attribute(path, timeline(path, [ev(1, Kind.EDIT, detail)]), None).unattributed


@pytest.mark.parametrize(("command", "agent_did", "person_did", "flagged"), [
    ("mv shop tests", lambda r: (r / "shop").rename(r / "tests/shop"), {"shop/evil.py": "e = 1\n"}, "shop/evil.py"),
    ("mv shop/other.py tests/", lambda r: (r / "shop/other.py").rename(r / "tests/other.py"),
     {"shop/other.py": "o = 666\n"}, "shop/other.py"),
    ("git rm shop/other.py", lambda r: run(r, "rm", "-q", "shop/other.py"), {"shop/other.py": "o = 666\n"},
     "shop/other.py"),
    ("git rm -r shop", lambda r: run(r, "rm", "-rq", "shop"), {"shop/new.py": "n = 1\n"}, "shop/new.py"),
])
def test_a_move_source_is_explained_only_as_a_removal(repo, command, agent_did, person_did, flagged):  # N1 source
    agent_did(repo)
    write(repo, person_did)
    a = attribute(repo, timeline(repo, [shell(1, command, repo)]), None)
    assert {h.path for h in a.unattributed} == {flagged}


def _two_line_case(tmp_path, final):
    """Unattributed paths when a person's version of two subagent one-line Edits (a=1 to a=2, b=1 to b=2) is final."""
    path = tmp_path / "repo"
    make_repo(path, {"src/f.py": "for x in y:\n    a = 1\nb = 1\n"}, when=T0)
    write(path, {"src/f.py": final})
    events = [_tool("Edit", path / "src/f.py", old_string="a = 1", new_string="a = 2"),
              _tool("Edit", path / "src/f.py", old_string="b = 1", new_string="b = 2")]
    return [h.path for h in attribute(path, timeline(path, events), None).unattributed]


def test_first_line_exception_pairs_old_and_new_lines_of_one_string(tmp_path):  # N3
    assert _two_line_case(tmp_path / "exact", "for x in y:\n    a = 2\nb = 2\n") == []
    assert _two_line_case(tmp_path / "swap", "for x in y:\n    b = 2\na = 2\n") == ["src/f.py"]
    assert _two_line_case(tmp_path / "in_place", "for x in y:\na = 2\n    b = 2\n") == ["src/f.py"]


def test_a_subagent_wrap_of_a_mid_line_edit_is_explained(tmp_path):  # P4
    path = tmp_path / "repo"
    make_repo(path, {"g.py": "def g():\n    foo()\n"}, when=T0)
    write(path, {"g.py": "def g():\n    if c:\n        foo()\n"})
    wrap = _tool("Edit", path / "g.py", old_string="foo()", new_string="if c:\n        foo()")
    assert attribute(path, timeline(path, [wrap]), None).unattributed == ()


def test_an_event_with_no_time_is_skipped_where_times_are_compared(tmp_path):
    path, incoming = _pull_setup(tmp_path, "2026-12-01T11:00:01Z")
    events = [shell(1, "git pull", path, when=T2), ev(2, Kind.TEXT, {"text": "x"}, when=""),
              shell(3, "git pull", path, when="")]
    a = attribute(path, timeline(path, events, first=T0), None)
    assert a.start == incoming and a.unattributed == ()


def _conflicted_rebase(tmp_path):
    """main has a person's commit L1 that conflicts with up and a commit L2, all before the session; up is ahead."""
    path = tmp_path / "repo"
    make_repo(path, {"shop/old.py": "x = 1\ny = 2\n", "tests/t.py": "t = 1\n"}, when=T0)
    run(path, "checkout", "-q", "-b", "up", when=T0)  # every entry of HEAD's reflog carries a date, as a real one does
    write(path, {"shop/old.py": "x = 1\ny = 7\n"})
    commit_all(path, "up", T0)
    run(path, "checkout", "-q", "main", when=T0)
    write(path, {"shop/old.py": "x = 1\ny = 8\n"})
    commit_all(path, "L1", T0)
    write(path, {"tests/t.py": "t = 5\n"})
    commit_all(path, "L2", T0)
    with pytest.raises(subprocess.CalledProcessError):
        run(path, "rebase", "up", when="2026-12-01T11:00:01Z")
    return path


def test_a_continued_rebase_ends_at_its_finish(tmp_path):  # probe_r5d
    path = _conflicted_rebase(tmp_path)
    write(path, {"shop/old.py": "x = 1\ny = 9\n"})
    run(path, "add", "-A")
    run(path, "-c", "core.editor=true", "rebase", "--continue", when="2026-12-01T11:10:01Z")
    finished = run(path, "rev-parse", "HEAD").strip()
    events = [shell(1, "git pull --rebase", path, when=T2),
              edit(2, path / "shop/old.py", "y = 8", "y = 9", when="2026-12-01T11:05:00Z"),
              shell(3, "git add -A && git rebase --continue", path, when="2026-12-01T11:10:00Z"),
              ev(4, Kind.TEXT, {"text": "done"}, when="2026-12-01T11:20:00Z")]
    a = attribute(path, timeline(path, events), None)
    assert a.start == finished and a.unattributed == ()


def test_an_aborted_rebase_ends_its_run(tmp_path):
    path = _conflicted_rebase(tmp_path)
    run(path, "rebase", "--abort", when="2026-12-01T11:05:01Z")
    run(path, "checkout", "-q", "-b", "side", when=T3)
    write(path, {"README": "r\n"})
    commit_all(path, "side", T3)
    run(path, "checkout", "-q", "main", when=T3)
    write(path, {"shop/pricing.py": "p = 1\n"})
    commit_all(path, "person", T3)
    run(path, "rebase", "-q", "side", when=T4)
    events = [shell(1, "git pull --rebase", path, when=T2),
              shell(2, "git rebase --abort", path, when="2026-12-01T11:05:00Z"),
              ev(3, Kind.TEXT, {"text": "done"}, when="2026-12-01T13:30:00Z")]
    a = attribute(path, timeline(path, events), None)
    assert [h.path for h in a.unattributed] == ["README", "shop/pricing.py"]


@pytest.mark.parametrize(("sub", "flag"), [(sub, flag) for sub, flags in _DATA["incoming_continuations"].items()
                                           for flag in flags])
def test_each_continuation_flag_is_not_a_new_incoming_command(sub, flag):
    assert _role(("git", sub, flag), sub) == ("abort" if flag in _DATA["run_ending_flags"] else "other")
    assert _role(("git", "-C", "x", sub), sub) == "new"


def test_continuation_data_entries():
    assert _DATA["incoming_continuations"] == {
        "rebase": ["--continue", "--skip", "--abort"], "merge": ["--continue", "--abort"],
        "cherry-pick": ["--continue", "--skip", "--abort"], "am": ["--continue", "--skip", "--abort"]}
    assert _DATA["run_ending_flags"] == ["--abort"]


@pytest.mark.parametrize("dest", [".", "./"])
def test_move_into_the_current_folder(repo, dest):
    (repo / "shop/other.py").rename(repo / "other.py")
    assert attribute(repo, timeline(repo, [shell(1, f"mv shop/other.py {dest}", repo)]), None).unattributed == ()
    (repo / "other.py").rename(repo / "tests/other.py")
    events = [shell(1, f"mv ../shop/other.py {dest}", repo / "tests")]
    assert attribute(repo, timeline(repo, events), None).unattributed == ()


def test_move_from_outside_the_repo_explains_where_it_lands(repo, tmp_path):
    (tmp_path / "out").mkdir()
    write(repo, {"tests/x.py": "x = 1\n", "tests/renamed.py": "y = 1\n"})
    events = [shell(1, f"mv {tmp_path}/out/x.py tests/", repo), shell(2, f"mv {tmp_path}/out/y.py tests/renamed.py",
                                                                        repo)]
    assert attribute(repo, timeline(repo, events), None).unattributed == ()
    assert [h.path for h in attribute(repo, timeline(repo, events[:1]), None).unattributed] == ["tests/renamed.py"]


def test_a_pull_entry_landing_after_the_last_event_is_found(tmp_path):
    path, incoming = _pull_setup(tmp_path, "2026-12-01T11:00:50Z")
    a = attribute(path, timeline(path, [shell(1, "git pull", path, when=T2)], first=T0), None)
    assert a.start == incoming and a.unattributed == ()


def _untracked_by_agent(repo, command, pathspec, ignore):
    """Unattributed (path, removed, added) after git rm --cached of pathspec, the agent recording command."""
    run(repo, "rm", "-rq", "--cached", "--", pathspec)
    if ignore:
        write(repo, {".gitignore": f"{pathspec}\n"})
        command = f"{command} && echo {pathspec} >> .gitignore"
    a = attribute(repo, timeline(repo, [shell(1, command, repo)]), None)
    return [(h.path, h.removed, h.added) for h in a.unattributed]


@pytest.mark.parametrize(("command", "pathspec"), [
    ("git rm --cached shop/other.py", "shop/other.py"), ("git rm -r --cached shop/other.py", "shop/other.py"),
    ("git rm --cached -r shop", "shop"), ("git rm -r --cached -- shop", "shop"),
    ("git rm --cached -- shop/other.py", "shop/other.py"), ("git -C shop rm --cached other.py", "shop/other.py"),
])
def test_git_rm_cached_explains_the_removal_of_a_kept_file(repo, command, pathspec):  # probe_rv6c
    assert _untracked_by_agent(repo, command, pathspec, ignore=True) == []


def test_a_plain_git_rm_record_does_not_explain_a_file_still_on_disk(repo):
    assert _untracked_by_agent(repo, "git rm shop/other.py", "shop/other.py", ignore=True) == [
        ("shop/other.py", ("o = 1",), ())]


def test_a_persons_lines_on_a_file_git_rm_cached_kept_are_flagged(repo):
    write(repo, {"shop/other.py": "o = 666  # person\n"})
    assert _untracked_by_agent(repo, "git rm --cached shop/other.py", "shop/other.py", ignore=False) == [
        ("shop/other.py", (), ("o = 666  # person",))]


@pytest.mark.parametrize(("sub", "flag"), [(sub, flag) for sub, flags in _DATA["index_only_flags"].items()
                                           for flag in flags])
def test_each_index_only_flag_keeps_the_file(sub, flag):
    assert _moved_paths(("git", sub, flag, "-r", "x"), "/r") == [("/r/x", None, True)]
    assert _moved_paths(("git", sub, "-r", flag, "--", "x"), "/r") == [("/r/x", None, True)]
    assert _moved_paths(("git", sub, "-r", "--", flag), "/r") == [(f"/r/{flag}", None, False)]
    assert _moved_paths(("git", sub, "x"), "/r") == [("/r/x", None, False)]


def test_index_only_flag_data_entries():
    assert _DATA["index_only_flags"] == {"rm": ["--cached"]}


WRITERS = json.loads((Path(attribution_module.__file__).with_name("data") / "writers.json").read_text(encoding="utf-8"))


def _example(entry) -> tuple[str, ...]:
    """An argv that runs the writer entry as the table means it."""
    return (*entry["command"].split(), *entry.get("needs", ())[:1], *(() if entry.get("alone") else (".",)))


@pytest.mark.parametrize("entry", WRITERS["writers"], ids=lambda e: e["command"])
def test_each_writer_entry_is_a_writer(entry):
    argv = _example(entry)
    assert is_writer(argv)
    assert is_writer(("/usr/local/bin/" + argv[0],) + argv[1:])
    for flag in entry.get("unless", ()):
        assert not is_writer(argv + (flag,))
    if entry.get("needs"):
        assert not is_writer(tuple(entry["command"].split()) + (".",))
    if entry.get("alone"):
        assert not is_writer(argv + ("test",))


def test_writer_negatives():
    assert not is_writer(())
    assert not is_writer(("ruff", "check", "."))
    assert not is_writer(("make", "generate"))
    assert is_writer(("python3.12", "-m", "black", "src"))
    assert is_writer(("ruff", "check", "--fix=true", "."))


def test_a_formatter_run_explains_hunks_under_its_folder(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n", "tests/test_pricing.py": "x = 1\n\n"})
    commit_all(repo, "formatted", T2)
    events = [shell(1, "ruff format .", repo / "shop", when=T2), shell(2, "git commit -qam formatted", repo, when=T2)]
    a = attribute(repo, timeline(repo, events), "2026-12-01T10:30:00Z")
    assert [h.path for h in a.unattributed] == ["tests/test_pricing.py"]
    assert a.after_last_check == ("tests/test_pricing.py",)


def test_a_writer_run_by_an_unlinked_agent_or_outside_the_repo_explains_nothing(repo, tmp_path):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    events = [shell(1, "ruff format .", repo, agent="sub"), shell(2, "ruff format .", tmp_path)]
    a = attribute(repo, timeline(repo, events, linked=False), T3)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_a_writer_before_the_last_check_is_not_after_it(tmp_path):
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    write(path, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(path, "agent commit after the check", T4)
    events = [shell(1, "ruff format .", path, when=T2), shell(2, "git commit -qam fmt", path, when=T4)]
    a = attribute(path, timeline(path, events, first=T1), T3)
    assert a.unattributed == () and a.after_last_check == ()


def test_a_writer_after_the_last_check_is_agent_work_like_an_edit(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(repo, "formatted", T4)
    a = attribute(repo, timeline(repo, [shell(7, "black shop", repo, when=T4), shell(8, "git commit -qam f", repo, when=T4)]),
                  T3)
    assert a.unattributed == () and a.after_last_check == ()


def test_a_check_only_formatter_explains_nothing(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    events = [shell(1, "ruff format --check . && black --diff . && prettier --check .", repo)]
    assert [h.path for h in attribute(repo, timeline(repo, events), T3).unattributed] == ["shop/pricing.py"]


def test_git_rm_cached_does_not_explain_lines_cut_from_a_re_tracked_file(repo):
    write(repo, {"shop/other.py": "o = 1\np = 2\nq = 3\nr = 4\n"})
    commit_all(repo, "four lines", T0)
    run(repo, "rm", "-q", "--cached", "--", "shop/other.py")
    write(repo, {"shop/other.py": "q = 3\nr = 4\n"})
    run(repo, "add", "--", "shop/other.py")
    a = attribute(repo, timeline(repo, [shell(1, "git rm --cached shop/other.py", repo)]), None)
    assert [(h.path, h.removed, h.added) for h in a.unattributed] == [("shop/other.py", ("o = 1", "p = 2"), ())]


# review item 4: a writer explains only the paths its kind writes, and only hunks the record places while it ran on

def test_every_writer_entry_names_the_paths_it_writes():
    assert all(entry.get("paths") for entry in WRITERS["writers"])


def test_a_root_writer_explains_only_its_own_paths(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n", "NOTES.md": "notes\n"})
    commit_all(repo, "formatted, and a note", T2)
    events = [shell(1, "ruff format .", repo, when=T2), shell(2, "git commit -qam fmt", repo, when=T2)]
    a = attribute(repo, timeline(repo, events), T3)
    assert [h.path for h in a.unattributed] == ["NOTES.md"]


def test_an_installer_explains_its_lockfile_but_not_other_files(repo):
    write(repo, {"package-lock.json": "{}\n", "shop/other.py": "o = 2\n"})
    commit_all(repo, "install", T2)
    a = attribute(repo, timeline(repo, [shell(1, "npm install", repo, when=T2)]), T3)
    assert [h.path for h in a.unattributed] == ["shop/other.py"]


def test_a_writer_with_no_paths_explains_nothing(repo, monkeypatch):
    monkeypatch.setattr(attribution_module, "_WRITERS", [{"command": "ruff format", "kind": "formatter"}])
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(repo, "formatted", T2)
    a = attribute(repo, timeline(repo, [shell(1, "ruff format .", repo, when=T2)]), T3)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_a_writer_does_not_explain_a_commit_after_the_sessions_last_event(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(repo, "formatted later by hand", T4)
    a = attribute(repo, timeline(repo, [shell(1, "ruff format .", repo, when=T2)]), T3)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]
    # the commit landed after the session: it is listed as such and does not lower the verdict
    assert a.after_last_check == () and a.after_session == ("shop/pricing.py",)


def test_a_writer_does_not_explain_a_commit_from_before_it_ran(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(repo, "formatted by hand first", "2026-12-01T10:30:00Z")
    a = attribute(repo, timeline(repo, [shell(1, "ruff format .", repo, when=T2), shell(2, "ls", repo, when=T3)]),
                  T3)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_a_formatter_explains_an_uncommitted_hunk_only_when_no_agent_commit_followed_it(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    assert attribute(repo, timeline(repo, [shell(1, "ruff format .", repo, when=T2)]), T3).unattributed == ()
    events = [shell(1, "ruff format .", repo, when=T2), shell(2, "git commit -qam nothing", repo, when=T2)]
    a = attribute(repo, timeline(repo, events), T3)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


# review round 2: a formatter explains formatting in the agent's first commit after it, whatever ran between;
# an installer explains its own files at any time after it ran

T2_30 = "2026-12-01T11:30:00Z"


def _formatted_and_committed(repo, between, text="a = 1\n\nb = 2\n", first="ruff format ."):
    """A formatter run at T2, the given events after it, and the agent's commit of the file at T3."""
    write(repo, {"shop/pricing.py": text})
    commit_all(repo, "formatted", T3)
    events = [shell(1, first, repo, when=T2), *between, shell(9, "git commit -qam fmt", repo, when=T3)]
    return attribute(repo, timeline(repo, events), T4)


@pytest.mark.parametrize("between", [
    [shell(2, "python -m pytest -q", "/", when=T2_30)],
    [edit(2, "/elsewhere/x.py", "x", "y", when=T2_30)],
    [ev(2, Kind.HUMAN, {"text": "go on"}, when=T2_30)],
    [shell(2, "git status && ls > files.txt", "/", when=T2_30)],
    [shell(2, "python -m pytest -q", "/", when="")],
], ids=["a test run", "an edit", "a person's message", "git then a write", "an event with no time"])
def test_a_formatter_explains_formatting_in_the_agents_first_commit_whatever_ran_between(repo, between):
    assert _formatted_and_committed(repo, between).unattributed == ()


def test_a_formatter_and_a_test_run_in_one_call_explain_formatting_in_the_next_commit(repo):
    assert _formatted_and_committed(repo, [], first="ruff format . && python -m pytest -q").unattributed == ()


@pytest.mark.parametrize("text", ["a = 1\nb = 2\nSECRET_DISCOUNT = 99\n", "a = 1\nb = 3\n", "a = 1\nb = -2\n"])
def test_a_formatter_does_not_explain_new_words_in_the_agents_commit(repo, text):
    a = _formatted_and_committed(repo, [shell(2, "python -m pytest -q", "/", when=T2_30)], text=text)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_a_formatter_explains_nothing_in_a_commit_the_record_does_not_show_the_agent_making(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(repo, "formatted", T3)
    events = [shell(1, "ruff format .", repo, when=T2), shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T4)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def test_an_installer_explains_its_files_during_the_session_after_it_ran_but_not_before(repo):
    write(repo, {"package.json": "{\n}\n"})
    commit_all(repo, "a person's manifest, before the install", "2026-12-01T10:30:00Z")
    write(repo, {"package.json": "{\n  \"name\": \"shop\"\n}\n", "package-lock.json": "{}\n"})
    commit_all(repo, "during the session", "2026-12-01T11:30:00Z")
    write(repo, {"node_modules/x/index.js": "x\n"})
    events = [shell(1, "npm install", repo, when=T2), shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    # the manifest's hunk holds the person's earlier lines, so the installer explains none of it
    assert [h.path for h in a.unattributed] == ["package.json"]


def test_an_installer_does_not_explain_a_commit_that_landed_after_the_session(repo):  # M3
    write(repo, {"package.json": "{\n}\n"})
    commit_all(repo, "a person's manifest, before the install", "2026-12-01T10:30:00Z")
    write(repo, {"package.json": "{\n  \"name\": \"shop\"\n}\n", "package-lock.json": "{}\n"})
    commit_all(repo, "after the session", T4)
    events = [shell(1, "npm install", repo, when=T2), shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert [h.path for h in a.unattributed] == ["package-lock.json", "package.json"]
    # package.json defines what npm runs, so it still counts; the lockfile does not
    assert a.after_last_check == ("package.json",) and a.after_session == ("package-lock.json", "package.json")


def test_a_writer_explains_its_commit_across_read_only_git_and_talk(repo):
    between = [shell(2, "cd shop && git status && git diff && git log -1 && git show && git add -A", repo, when=T2_30),
               ev(3, Kind.TEXT, {"text": "Formatted; committing."}, when=T2_30)]
    assert _formatted_and_committed(repo, between).unattributed == ()


def test_a_writer_does_not_explain_a_hunk_from_before_it_in_a_file_its_commit_touches(repo):
    write(repo, {"shop/pricing.py": "a = 1\nb = 2\nSECRET = 99\n"})
    commit_all(repo, "a person's line, before the formatter", "2026-12-01T10:30:00Z")
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\nSECRET = 99\n"})
    commit_all(repo, "formatted", T2)
    events = [shell(1, "ruff format .", repo, when=T2), shell(2, "git commit -qam fmt", repo, when=T2)]
    a = attribute(repo, timeline(repo, events), T3)
    assert [h.added for h in a.unattributed] == [("SECRET = 99",)]


def test_a_writer_does_not_explain_a_hunk_in_a_later_commit_than_its_first(repo):
    write(repo, {"shop/other.py": "o = 1\n\n"})
    commit_all(repo, "formatted other", T2)
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(repo, "pricing, later", T3)
    events = [shell(1, "ruff format .", repo, when=T2), shell(2, "git commit -qam fmt", repo, when=T2),
              shell(3, "git commit -qam more", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T4)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]


def _path_cases():
    """Each (writer command, path pattern) in the writer table."""
    return [pytest.param(e, p, id=f"{e['command']}:{p}") for e in WRITERS["writers"] for p in e.get("paths", ())]


def _sample(pattern: str) -> str:
    """A path the pattern means: any folders become src/, a name wildcard mod, a folder pattern a file inside it."""
    return pattern.replace("**/", "src/").replace("*", "mod") + ("f" if pattern.endswith("/") else "")


def _near_misses(pattern: str) -> list[str]:
    """Paths one step off the pattern: a longer name, and for a root-only pattern the same name in a subfolder."""
    sample = _sample(pattern)
    longer = sample[:-2] + ".orig/f" if pattern.endswith("/") else sample + ".orig"
    return [longer] + ([] if pattern.startswith("**/") else ["sub/" + sample])


@pytest.mark.parametrize(("entry", "pattern"), _path_cases())
def test_each_writer_path_pattern_matches_its_sample_and_not_a_near_miss(entry, pattern):
    rx = attribution_module._glob(pattern)
    assert rx.fullmatch(_sample(pattern))
    for miss in _near_misses(pattern):
        assert not rx.fullmatch(miss), miss
    writer = attribution_module._Writer(entry["kind"], "web", (rx,), 1, 0, None)
    assert attribution_module._writes(writer, "web/" + _sample(pattern))
    assert not attribution_module._writes(writer, _sample(pattern))


@pytest.mark.parametrize("entry", WRITERS["writers"], ids=lambda e: e["command"])
def test_each_writer_entry_names_its_kind(entry):
    assert entry["kind"] in ("installer", "formatter")
    # a formatter's list is whole file types; an installer's names its own files and folders
    assert (entry["kind"] == "formatter") is all(re.fullmatch(r"\*\*/\*\.\w+", p) for p in entry["paths"])


# review round 3: a commit later in the formatter's own call is the agent's first commit after it

def test_a_commit_later_in_the_formatters_own_call_counts(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(repo, "formatted", T2)
    events = [shell(1, "ruff format . && git add -A && git commit -qm fmt", repo, when=T2)]
    assert attribute(repo, timeline(repo, events), T3).unattributed == ()


def test_a_commit_before_the_formatter_in_its_own_call_does_not_count(repo):
    write(repo, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(repo, "formatted", T2)
    events = [shell(1, "git commit -qam wip && ruff format .", repo, when=T2)]
    assert [h.path for h in attribute(repo, timeline(repo, events), T3).unattributed] == ["shop/pricing.py"]


def _commit_window_events(note):
    """A formatter, the agent's commit, then (maybe) a record-only event, then a real event after the commit's time."""
    return [shell(1, "ruff format .", "REPO", when=T2), shell(2, "git commit -qam fmt", "REPO", when=T2), *note,
            shell(9, "echo done", "REPO", when=T4)]


def _note(kind):
    """A record-only event stamped at the commit's own second."""
    return ev(5, kind, {"text": "rules", "file_type": "Project"}, when=T2)


@pytest.mark.parametrize("kind", [Kind.INSTRUCTION, Kind.PROMPT, Kind.DERIVED])
def test_a_record_only_event_after_a_commit_does_not_shrink_its_window(tmp_path, kind):
    """The agent's commit is dated between the commit call and the next real event; an instructions attachment
    stamped at the call must not become that next event."""
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    write(path, {"shop/pricing.py": "a = 1\n\nb = 2\n"})
    commit_all(path, "formatted", T3)

    def run_with(note):
        events = [e if e.detail.get("cwd") != "REPO" else
                  ev(e.seq, e.kind, {**e.detail, "cwd": str(path)}, when=e.timestamp)
                  for e in _commit_window_events(note)]
        return attribute(path, timeline(path, events, first=T1), T4)
    without, with_note = run_with([]), run_with([_note(kind)])
    assert without.unattributed == () and with_note.unattributed == without.unattributed
    assert with_note.after_last_check == without.after_last_check and with_note.gaps == without.gaps


# ---- SV-AT: the verdict is about the session's work (M1, M2, M3, M6 and the nits)

T2_30 = "2026-12-01T11:30:00Z"
T3_30 = "2026-12-01T12:30:00Z"


def _after_gap_paths(a):
    """The paths of the changed-after-the-session notes in an attribution's own gaps."""
    return [g.text.split("`")[1] for g in a.gaps if g.code == "changed_after_session"]


def test_a_person_s_commit_after_the_session_is_listed_and_never_late(repo):  # M1
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    write(repo, {"README.md": "docs\n"})
    commit_all(repo, "person, after the session", T4)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert [h.path for h in a.unattributed] == ["README.md"]
    assert a.after_last_check == () and a.after_session == ("README.md",) and a.mixed == ()


def test_a_hand_commit_inside_the_session_after_the_last_check_is_still_late(repo):  # M1 false-positive check
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    write(repo, {"README.md": "docs\n"})
    commit_all(repo, "person, during the session", T3_30)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", repo, when=T3),
              ev(3, Kind.TEXT, {"text": "Done."}, when=T4)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.after_last_check == ("README.md",) and a.after_session == () and a.mixed == ()


def test_an_upstream_commit_dated_before_the_session_and_brought_in_after_it_is_listed(tmp_path):  # M1
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    run(path, "branch", "upstream")
    run(path, "switch", "-q", "upstream")
    write(path, {"README.md": "teammate\n", "util.py": "def g():\n    return 3\n"})
    commit_all(path, "teammate, before the session", "2026-12-01T08:00:00Z")
    run(path, "switch", "-q", "main", when="2026-12-01T09:30:00Z")  # HEAD is back on main before the session
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(path, "session", T2)
    run(path, "merge", "-q", "--no-edit", "upstream", when=T4)  # the person brings it in after the session
    events = [edit(1, path / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", path, when=T3)]
    a = attribute(path, timeline(path, events), T3)
    assert [h.path for h in a.unattributed] == ["README.md", "util.py"]
    assert a.after_last_check == () and a.after_session == ("README.md", "util.py") and a.mixed == ()
    # the merge commit is dated after the session, so `findings.changed_after_session` names both files: no second note
    assert _after_gap_paths(a) == []


def test_a_rebase_after_the_session_brings_in_an_older_commit_that_is_listed_once(tmp_path):  # M1
    path = tmp_path / "repo"
    make_repo(path, FILES, when=T0)
    run(path, "branch", "upstream")
    run(path, "switch", "-q", "upstream")
    write(path, {"README.md": "teammate\n"})
    commit_all(path, "teammate", "2026-12-01T08:00:00Z")
    run(path, "switch", "-q", "main", when="2026-12-01T09:30:00Z")  # HEAD is back on main before the session
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(path, "session", T2)
    run(path, "rebase", "-q", "upstream", when=T4)
    events = [edit(1, path / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", path, when=T3)]
    a = attribute(path, timeline(path, events), T3)
    assert [h.path for h in a.unattributed] == ["README.md"]
    assert a.after_last_check == () and a.mixed == () and a.after_session == ("README.md",)
    # the teammate's commit is dated before the session and no commit dated after it names the file: the note is here
    assert _after_gap_paths(a) == ["README.md"]
    assert all("(commit `" in g.text and g.affects == () for g in a.gaps if g.code == "changed_after_session")


def test_a_later_commit_to_a_path_the_session_edited_is_mixed(repo):  # M3, the field's contract
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\nSECRET = 99\n"})
    commit_all(repo, "person, after the session", T4)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert [h.added for h in a.unattributed] == [("b = 3", "SECRET = 99")]
    assert a.after_last_check == () and a.after_session == ("shop/pricing.py",) and a.mixed == ("shop/pricing.py",)


def test_a_later_commit_to_a_path_the_session_did_not_touch_is_not_mixed(repo):  # M3 false-positive check
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    write(repo, {"shop/other.py": "o = 1\nSECRET = 99\n"})
    commit_all(repo, "person, after the session", T4)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.mixed == () and a.after_session == ("shop/other.py",) and a.after_last_check == ()


@pytest.mark.parametrize("command, session_text", [
    ("cp shop/pricing.py ../x && cat ../x > shop/pricing.py", "a = 1\nb = 3\n"),
    ("sed -i 's/b = 2/b = 3/' shop/pricing.py", "a = 1\nb = 3\n"),
    ("echo 'b = 3' >> shop/pricing.py", "a = 1\nb = 2\nb = 3\n"),
])
def test_an_earlier_shell_write_does_not_explain_a_later_persons_change(repo, command, session_text):  # M3
    write(repo, {"shop/pricing.py": session_text})
    commit_all(repo, "session", T2)
    write(repo, {"shop/pricing.py": session_text + "def debug_backdoor():\n    return 1\n"})
    commit_all(repo, "person, after the session", T4)
    events = [shell(1, command, repo, when=T2), shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.after_last_check == () and a.mixed == ("shop/pricing.py",)
    assert any("debug_backdoor" in line for h in a.unattributed for line in h.added)


def test_an_earlier_shell_write_still_explains_the_sessions_own_change(repo):  # M3 false-positive check
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    events = [shell(1, "sed -i 's/b = 2/b = 3/' shop/pricing.py", repo, when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.unattributed == () and a.mixed == () and a.after_session == ()


def test_an_earlier_move_does_not_explain_a_later_persons_change(repo):  # M3
    run(repo, "mv", "shop/other.py", "shop/moved.py")
    commit_all(repo, "session", T2)
    write(repo, {"shop/moved.py": "o = 1\ndef later():\n    return 7\n"})
    commit_all(repo, "person, after the session", T4)
    events = [shell(1, "git mv shop/other.py shop/moved.py", repo, when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert "shop/moved.py" in a.mixed and a.after_last_check == ()


def test_a_move_alone_is_still_explained(repo):  # M3 false-positive check
    run(repo, "mv", "shop/other.py", "shop/moved.py")
    commit_all(repo, "session", T2)
    events = [shell(1, "git mv shop/other.py shop/moved.py", repo, when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.unattributed == () and a.mixed == ()


def test_an_installer_run_does_not_explain_a_later_persons_dependency(tmp_path):  # M3
    path = tmp_path / "repo"
    make_repo(path, {**FILES, "requirements.txt": "requests==2.0\n"}, when=T0)
    write(path, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(path, "session", T2)
    write(path, {"requirements.txt": "requests==2.0\nreqeusts-helper==0.0.1\n"})
    commit_all(path, "person, after the session", T4)
    events = [edit(1, path / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python3 -m pip install -r requirements.txt", path, when=T2),
              shell(3, "python -m pytest -q", path, when=T3)]
    a = attribute(path, timeline(path, events), T3)
    assert [h.path for h in a.unattributed] == ["requirements.txt"]
    assert a.after_last_check == () and a.after_session == ("requirements.txt",)
    assert a.mixed == ()  # the session did not change that file


def _agent_made(repo, with_script, script_when):
    """An unexplained change committed by the agent's own `git commit` after the last check (the usual order)."""
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T3_30)
    events = [shell(1, "python3 -m pytest -q", repo, when=T3),
              shell(3, "git add -A && git commit -qm fix", repo, when=T3_30),
              ev(4, Kind.TEXT, {"text": "Done."}, when="2026-12-01T12:31:00Z")]
    if with_script:
        events.insert(0, shell(0, "python3 gen.py", repo, when=script_when))
    return attribute(repo, timeline(repo, events), T3)


def test_a_change_the_agent_committed_after_the_check_is_the_agents_when_a_script_ran_before_it(repo):  # M2
    a = _agent_made(repo, True, T2)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"] and a.after_last_check == ()


def test_a_change_the_agent_committed_with_no_script_at_all_is_still_late(repo):  # M2 false-positive check
    a = _agent_made(repo, False, T2)
    assert a.after_last_check == ("shop/pricing.py",)


def test_a_script_after_the_last_check_keeps_the_change_late(repo):  # M2: the content was not there when it ran
    a = _agent_made(repo, True, "2026-12-01T12:10:00Z")
    assert a.after_last_check == ("shop/pricing.py",)


def test_uncommitted_unexplained_work_is_late_whoever_made_it(repo):  # M2 false-positive check
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [shell(0, "python3 gen.py", repo, when=T2), shell(1, "python3 -m pytest -q", repo, when=T3)]
    assert attribute(repo, timeline(repo, events), T3).after_last_check == ("shop/pricing.py",)


def test_a_hand_commit_in_the_session_is_late_even_with_a_script_before_the_check(repo):  # M2 false-positive check
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "a person, after the last check", T3_30)  # no `git commit` of the agent's matches it
    events = [shell(0, "python3 gen.py", repo, when=T2), shell(1, "python3 -m pytest -q", repo, when=T3),
              ev(2, Kind.TEXT, {"text": "Done."}, when="2026-12-01T12:31:00Z")]
    assert attribute(repo, timeline(repo, events), T3).after_last_check == ("shop/pricing.py",)


PATCH_TEXT = "--- a/shop/pricing.py\n+++ b/shop/pricing.py\n@@ -2 +2 @@\n-b = 2\n+b = 3\n"


@pytest.mark.parametrize("command", [
    "git apply fix.patch", "patch -p1 < fix.patch", "patch -p1 -i fix.patch", "git apply -",
])
def test_a_patch_the_agent_wrote_and_applied_explains_the_files_it_names(repo, command):  # M2
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n", "fix.patch": PATCH_TEXT})
    commit_all(repo, "session", T2)
    events = [ev(1, Kind.EDIT, {"path": str(repo / "fix.patch"), "tool": "Write", "old": None, "new": PATCH_TEXT,
                                "create": True, "hunks": None}, when=T2),
              shell(2, command, repo, when=T2), shell(3, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.unattributed == ()


def test_a_patch_the_agent_did_not_write_names_no_path(repo):  # M2 false-positive check
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    events = [shell(2, "git apply someone.patch", repo, when=T2), shell(3, "python -m pytest -q", repo, when=T3)]
    assert [h.path for h in attribute(repo, timeline(repo, events), T3).unattributed] == ["shop/pricing.py"]


@pytest.mark.parametrize("command", [
    "perl -pi -e 's/b = 2/b = 3/' shop/pricing.py", "git checkout feature -- shop/pricing.py",
    "git restore --source=feature shop/pricing.py",
])
def test_perl_in_place_and_git_checkout_of_a_path_are_the_agents_writes(repo, command):  # M2
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    events = [shell(2, command, repo, when=T2), shell(3, "python -m pytest -q", repo, when=T3)]
    assert attribute(repo, timeline(repo, events), T3).unattributed == ()


def test_perl_without_in_place_writes_nothing(repo):  # M2 false-positive check
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    events = [shell(2, "perl -pe 's/b = 2/b = 3/' shop/pricing.py", repo, when=T2),
              shell(3, "python -m pytest -q", repo, when=T3)]
    assert [h.path for h in attribute(repo, timeline(repo, events), T3).unattributed] == ["shop/pricing.py"]


NOTEBOOK = json.dumps({"cells": [{"cell_type": "code", "execution_count": None, "id": "c1", "metadata": {},
                                  "outputs": [], "source": ["x = 1\n", "print(x)"]}], "metadata": {}, "nbformat": 4,
                       "nbformat_minor": 5}, indent=1) + "\n"


def _notebook_session(tmp_path, new_source, final):
    path = tmp_path / "repo"
    make_repo(path, {**FILES, "analysis.ipynb": NOTEBOOK}, when=T0)
    write(path, {"analysis.ipynb": final})
    detail = _edit_detail("NotebookEdit", {"notebook_path": str(path / "analysis.ipynb"), "cell_id": "c1",
                                           "new_source": new_source, "edit_mode": "replace"}, {})
    events = [ev(1, Kind.EDIT, detail, when=T2), shell(2, "python -m pytest -q", path, when=T3)]
    return attribute(path, timeline(path, events), T3)


def test_a_notebook_edit_explains_the_cell_text_it_wrote(tmp_path):  # M2
    final = NOTEBOOK.replace('"x = 1\\n"', '"x = 2\\n"')
    assert final != NOTEBOOK
    assert _notebook_session(tmp_path, "x = 2\nprint(x)", final).unattributed == ()


def test_a_notebook_edit_does_not_explain_a_cell_it_did_not_write(tmp_path):  # M2 false-positive check
    final = NOTEBOOK.replace('"x = 1\\n"', '"x = 2\\n"').replace('"print(x)"', '"import os; print(os.environ)"')
    a = _notebook_session(tmp_path, "x = 2\nprint(x)", final)
    assert [h.path for h in a.unattributed] == ["analysis.ipynb"]


def test_a_notebook_edit_does_not_explain_a_changed_kernel_or_other_metadata(tmp_path):  # M2 false-positive check
    final = NOTEBOOK.replace('"nbformat": 4', '"nbformat": 4,\n "language_info": {"name": "python"}').replace(
        '"x = 1\\n"', '"x = 2\\n"')
    a = _notebook_session(tmp_path, "x = 2\nprint(x)", final)
    assert [h.path for h in a.unattributed] == ["analysis.ipynb"]


def test_an_unlinked_agents_edit_is_named_in_a_gap(repo):  # N1
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", agent="sub", when=T2)]
    a = attribute(repo, timeline(repo, events, linked=False), T3)
    assert [h.path for h in a.unattributed] == ["shop/pricing.py"]
    gaps = [g for g in a.gaps if g.code == "unlinked_edit"]
    assert len(gaps) == 1 and "shop/pricing.py" in gaps[0].text and "could not be linked" in gaps[0].text


def test_a_linked_agents_edit_makes_no_unlinked_gap(repo):  # N1 false-positive check
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", agent="sub", when=T2)]
    a = attribute(repo, timeline(repo, events, linked=True), T3)
    assert a.unattributed == () and not [g for g in a.gaps if g.code == "unlinked_edit"]


# ---- M6: pairing the first lines of edits against a big hunk is linear


def _old_pair_off(r_left, a_left, old, new):
    """The quadratic pairing this replaced, kept to show the new one gives the same lines."""
    for r in r_left:
        if r.strip() != old:
            continue
        for a in a_left:
            if a.strip() == new and attribution_module._indent(a) == attribution_module._indent(r):
                r_left.remove(r)
                a_left.remove(a)
                return True
    return False


def _old_pairing(r_left, a_left, pairs):
    r_left, a_left = list(r_left), list(a_left)
    for (old, new), count in pairs.items():
        for _ in range(min(count, len(a_left))):
            if not _old_pair_off(r_left, a_left, old, new):
                break
    return r_left, a_left


def test_pairing_gives_the_lines_the_quadratic_pairing_gave():
    import random

    rng = random.Random(7)
    words = ["", "x", "y = 1", "  y = 1", "    y = 1", "    z", "\tz", "   "]
    for _ in range(400):
        r = [rng.choice(words) for _ in range(rng.randint(0, 12))]
        a = [rng.choice(words) for _ in range(rng.randint(0, 12))]
        pairs = Counter()
        for _ in range(rng.randint(0, 4)):
            pairs[(rng.choice(words).strip(), rng.choice(words).strip())] += rng.choice([1, 2, 3, 1 << 30])
        want_r, want_a = _old_pairing(r, a, pairs)
        got_r, got_a = attribution_module._pair_all(list(r), list(a), pairs)
        assert (sorted(got_r), sorted(got_a)) == (sorted(want_r), sorted(want_a)), (r, a, pairs)


def test_a_pair_of_edit_lines_against_a_big_hunk_takes_linear_time():  # M6: 8.8 s per pair at 32,000 lines before
    import time

    n = 32000
    removed = tuple("" if i % 2 else f"    old_{i}" for i in range(n))  # half blank
    added = tuple(f"    new_{i}" for i in range(n))
    hunk = Hunk("big.py", 1, n, 1, n, removed, added)
    # edits whose old text starts with a newline: the blank removed lines are candidates, and no added line is theirs
    pairs = Counter({("", "absent_a"): 1, ("", "absent_b"): 1, ("", "absent_c"): 1})
    edit_lines = attribution_module._Edit(Counter(), Counter(), pairs, True)
    started = time.monotonic()
    done = attribution_module._explained(hunk, {"big.py": [edit_lines]}, set(), [], set(), set(),
                                         attribution_module._After())
    took = time.monotonic() - started
    assert done is False  # the added lines are not the edits' own
    assert took < 2.0, f"{took:.1f} s"


def test_a_setting_file_changed_after_the_session_still_counts_as_after_the_last_check(repo):  # it decides what runs
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    write(repo, {".session-verdict.json": "{}\n", "README.md": "docs\n"})
    commit_all(repo, "person, after the session", T4)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.after_last_check == (".session-verdict.json",)
    assert a.after_session == (".session-verdict.json", "README.md")


@pytest.mark.parametrize("name", ["pytest.ini", "tox.ini", "setup.cfg", "conftest.py", "sub/conftest.py", "package.json",
                                  "tests/test_pricing.py", "tests/helpers.py", "shop/test_extra.py"])
def test_a_runner_config_or_test_file_changed_after_the_session_still_counts(repo, name):
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    write(repo, {name: "x = 99\n"})
    commit_all(repo, "person, after the session", T4)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.after_last_check == (name,) and a.after_session == (name,)
    assert [g.code for g in a.gaps if g.code == "check_defining_changed_after_session"] == [
        "check_defining_changed_after_session"]


@pytest.mark.parametrize("name", ["README.md", "docs/guide.md", "shop/util.py", "LICENSE"])
def test_another_file_changed_after_the_session_never_counts(repo, name):  # correct case
    write(repo, {"shop/pricing.py": "a = 1\nb = 3\n"})
    commit_all(repo, "session", T2)
    write(repo, {name: "x = 99\n"})
    commit_all(repo, "person, after the session", T4)
    events = [edit(1, repo / "shop/pricing.py", "b = 2", "b = 3", when=T2),
              shell(2, "python -m pytest -q", repo, when=T3)]
    a = attribute(repo, timeline(repo, events), T3)
    assert a.after_last_check == () and a.after_session == (name,)
    assert not [g for g in a.gaps if g.code == "check_defining_changed_after_session"]
