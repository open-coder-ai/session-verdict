"""Tests for finding sessions, candidates and subagent files."""

import json
import os
import pathlib

import pytest
from builders import SessionWriter

from session_verdict.locate import (
    LocateError,
    NoSession,
    config_dir,
    find_session,
    find_transcript,
    list_candidates,
    read_meta,
    subagent_files,
    valid_session_id,
)
from session_verdict.records import read_jsonl

SID = "0a1b2c3d-0000-4000-8000-00000000000a"


def test_session_id_with_path_parts_is_refused(tmp_path):
    for bad in ["../x", "a/b", "abc\x00def", "short"]:
        with pytest.raises(LocateError):
            find_session(tmp_path, bad)


def test_bad_session_id_refused_before_any_filesystem_use(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("filesystem touched")

    for name in ["glob", "iterdir", "exists", "is_dir", "is_file", "stat"]:
        monkeypatch.setattr(pathlib.Path, name, boom)
    monkeypatch.setattr(os, "scandir", boom)
    for bad in ["../../etc/passwd", "abcdefgh/..", "abcdefgh\x00", "abcdefgh\n", ".."]:
        with pytest.raises(LocateError):
            find_session(tmp_path, bad)


def test_valid_session_id_bounds():
    assert valid_session_id(SID) and valid_session_id("session_019abcdEFG")
    assert valid_session_id("a" * 8) and valid_session_id("a" * 128)
    for bad in ["a" * 7, "a" * 129, "-abcdefgh", "_abcdefgh", "abcdefgh\n", "abcdefg.h", "abcdefgh\u00e9", ""]:
        assert not valid_session_id(bad)


def test_find_session_by_id(tmp_path):
    w = SessionWriter(tmp_path, "/work/repo", SID)
    w.human("go")
    path = w.finish()
    assert find_session(tmp_path, SID) == path


def test_find_session_no_match_and_two_matches(tmp_path):
    with pytest.raises(LocateError, match="no session"):
        find_session(tmp_path, SID)
    for cwd in ["/work/repo", "/work/other"]:
        w = SessionWriter(tmp_path, cwd, SID)
        w.human("go")
        w.finish()
    with pytest.raises(LocateError, match="more than one"):
        find_session(tmp_path, SID)


def test_config_dir_order(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Path.home() reads this on Windows
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "env"))
    assert config_dir(str(tmp_path / "given")) == tmp_path / "given"
    assert config_dir(None) == tmp_path / "env"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert config_dir(None) == tmp_path / "home" / ".claude"


def test_candidates_come_from_content_not_mtime(tmp_path):
    cfg, repo = tmp_path / "cfg", tmp_path / "repo"
    repo.mkdir()
    first_id, second_id = "zz000000-0000-4000-8000-000000000001", "aa000000-0000-4000-8000-000000000002"
    first = SessionWriter(cfg, str(repo), first_id)
    first.human("first ask")
    first_file = first.finish()
    second = SessionWriter(cfg, str(repo), second_id, start="2026-12-03T09:00:00Z")
    second.human("second ask")
    second_file = second.finish()
    elsewhere = SessionWriter(cfg, "/work/elsewhere", "bb000000-0000-4000-8000-000000000003")
    elsewhere.human("not this folder")
    elsewhere.finish()
    os.utime(first_file, (2_000_000_000, 2_000_000_000))
    os.utime(second_file, (1_000_000_000, 1_000_000_000))
    got = list_candidates(cfg, repo)
    assert [c.session_id for c in got] == [first_id, second_id]
    assert [c.first_prompt for c in got] == ["first ask", "second ask"]
    assert got[0].first_timestamp.startswith("2026-12-02T09:00:00") and got[0].cwd == str(repo)


def test_candidates_ignore_the_folder_name(tmp_path):
    cfg, repo = tmp_path / "cfg", tmp_path / "repo"
    repo.mkdir()
    w = SessionWriter(cfg, str(repo), SID)
    w.human("go")
    path = w.finish()
    moved = cfg / "projects" / "-unrelated-name" / path.name
    moved.parent.mkdir(parents=True)
    path.rename(moved)
    assert [c.session_id for c in list_candidates(cfg, repo)] == [SID]
    decoy = SessionWriter(cfg, "/work/elsewhere", "bb000000-0000-4000-8000-000000000003")
    decoy.human("go")
    decoy_path = decoy.finish()
    copied = path.parent / decoy_path.name
    copied.write_bytes(decoy_path.read_bytes())
    assert [c.session_id for c in list_candidates(cfg, repo)] == [SID]


def test_candidate_found_when_session_moved_into_the_repo(tmp_path):
    cfg, repo = tmp_path / "cfg", tmp_path / "repo"
    repo.mkdir()
    w = SessionWriter(cfg, str(tmp_path), SID)
    w.human("go")
    w.raw({"type": "user", "cwd": str(repo), "sessionId": SID, "timestamp": "2026-12-02T09:00:05.000Z"})
    w.finish()
    got = list_candidates(cfg, repo)
    assert [(c.session_id, c.cwd) for c in got] == [(SID, str(tmp_path))]


def test_workflow_journal_is_not_an_agent(tmp_path):
    session_file = tmp_path / "projects" / "-work-repo" / f"{SID}.jsonl"
    subagents = session_file.parent / SID / "subagents"
    workflow = subagents / "workflows" / "wf_0001"
    workflow.mkdir(parents=True)
    session_file.write_text('{"type": "user"}\n')
    record = '{"type": "user", "isSidechain": true}\n'
    (subagents / "agent-a1.jsonl").write_text(record)
    (subagents / "agent-a1.meta.json").write_text('{"toolUseId": "toolu_1"}')
    (workflow / "agent-a2.jsonl").write_text(record)
    (workflow / "agent-a2.meta.json").write_text('{"workflowPhase": "run"}')
    (workflow / "agent-a2.prefix.json").write_text("{}")
    (workflow / "journal.jsonl").write_text('{"type": "launched"}\n{"type": "started", "agentId": "a2"}\n')
    (subagents / "journal.jsonl").write_text('{"type": "launched"}\n')
    assert [p.name for p in subagent_files(session_file)] == ["agent-a1.jsonl", "agent-a2.jsonl"]


def test_subagent_files_none_when_folder_missing(tmp_path):
    assert subagent_files(tmp_path / f"{SID}.jsonl") == []


def test_read_meta_missing_or_broken_is_none(tmp_path):
    agent = tmp_path / "agent-a1.jsonl"
    agent.write_text("")
    assert read_meta(agent) is None
    (tmp_path / "agent-a1.meta.json").write_bytes(b'{"toolUseId": ')
    assert read_meta(agent) is None
    (tmp_path / "agent-a1.meta.json").write_bytes(b"[1]")
    assert read_meta(agent) is None
    (tmp_path / "agent-a1.meta.json").write_bytes(b'\xef\xbb\xbf{"finished": true}')
    assert read_meta(agent) == {"finished": True}


def test_builder_spawn_links_by_tool_use_id(tmp_path):
    w = SessionWriter(tmp_path, "/work/repo", SID)
    w.human("go")
    sub = w.spawn_subagent("Run the suite", "run the tests")
    sub.bash("python3 -m pytest -q", "2 passed")
    sub.say("2 passed")
    sub.finish()
    unfinished = w.spawn_subagent("Look around", "read the docs")
    unfinished.say("reading")
    unfinished.finish(finished=False)
    main = w.finish()
    files = subagent_files(main)
    assert [p.name for p in files] == sorted(f"agent-{s.agent_id}.jsonl" for s in (sub, unfinished))
    data = [x.data for x in read_jsonl(main).records]
    spawns = [b for d in data if d["type"] == "assistant" for b in d["message"]["content"] if b["type"] == "tool_use"]
    results = [d for d in data if d["type"] == "user" and isinstance(d["message"]["content"], list)]
    meta = read_meta(subagents_file(main, sub.agent_id))
    assert meta["toolUseId"] == spawns[0]["id"] and meta["finished"] is True and meta["spawnDepth"] == 1
    assert results[0]["message"]["content"][0]["tool_use_id"] == spawns[0]["id"]
    assert results[0]["toolUseResult"]["agentId"] == sub.agent_id
    assert "finished" not in read_meta(subagents_file(main, unfinished.agent_id))
    assert len(results) == 1
    sub_records = [x.data for x in read_jsonl(subagents_file(main, sub.agent_id)).records]
    assert sub_records[0]["parentUuid"] is None and sub_records[0]["message"]["content"] == "run the tests"
    assert all(r["isSidechain"] and r["agentId"] == sub.agent_id and r["sessionId"] == SID for r in sub_records)
    assert not any("toolUseResult" in r for r in sub_records)


def test_builder_handback_and_child_shapes(tmp_path):
    w = SessionWriter(tmp_path, "/work/repo", SID)
    sub = w.spawn_subagent("Run the suite", "run the tests")
    sub.handback("all pass")
    sub.finish()
    w.child_session("fix the docs", "session_child0001")
    w.child_report("session_child0001", "docs fixed")
    data = [x.data for x in read_jsonl(w.finish()).records]
    results = [d["toolUseResult"] for d in data if "toolUseResult" in d]
    assert results[0]["handbackReport"]["text"] == "all pass" and results[0]["agentId"] == sub.agent_id
    assert json.loads(results[1][0]["text"])["ccr"]["id"] == "session_child0001"
    note = results[2]["notifications"][0]
    assert note["origin"] == "mcp_send_message"
    assert note["content"].startswith('<cross-session-message from-session="session_child0001">')
    assert "docs fixed" in note["content"]
    peers = [d for d in data if d["type"] == "attachment"]
    assert peers[0]["attachment"]["origin"]["kind"] == "peer" and peers[0]["attachment"]["origin"]["handback"] is True


def subagents_file(main, agent_id):
    """Path of one subagent file beside a main session file."""
    return main.parent / main.stem / "subagents" / f"agent-{agent_id}.jsonl"


def test_not_found_is_a_no_session_that_is_still_a_locate_error(tmp_path):
    with pytest.raises(NoSession) as info:
        find_session(tmp_path, SID)
    assert isinstance(info.value, LocateError) and SID in info.value.message
    with pytest.raises(LocateError) as bad:
        find_session(tmp_path, "../x")
    assert not isinstance(bad.value, NoSession)


def test_find_transcript_by_path(tmp_path):
    path = tmp_path / "t" / f"{SID}.jsonl"
    path.parent.mkdir()
    path.write_text("{}\n")
    assert find_transcript(str(path), ()) == path


@pytest.mark.parametrize("name", ["notes.txt", "short.jsonl", "a b c d e f g h.jsonl", "..jsonl"])
def test_find_transcript_needs_a_session_id_as_its_file_name(tmp_path, name):
    with pytest.raises(LocateError) as info:
        find_transcript(str(tmp_path / name), ())
    assert not isinstance(info.value, NoSession)


def test_find_transcript_missing_or_not_a_file(tmp_path):
    with pytest.raises(NoSession, match="no transcript file"):
        find_transcript(str(tmp_path / f"{SID}.jsonl"), ())
    (tmp_path / f"{SID}.jsonl").mkdir()
    with pytest.raises(NoSession, match="not a regular file"):
        find_transcript(str(tmp_path / f"{SID}.jsonl"), ())


def test_find_transcript_refuses_a_file_in_or_linked_into_a_forbidden_folder(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    inside = repo / f"{SID}.jsonl"
    inside.write_text("{}\n")
    with pytest.raises(NoSession, match="inside the repo"):
        find_transcript(str(inside), (str(repo),))
    link = tmp_path / "out" / inside.name
    link.parent.mkdir()
    link.symlink_to(inside)
    with pytest.raises(NoSession):
        find_transcript(str(link), (str(repo),))


def test_find_transcript_refuses_a_link_that_leaves_its_folder(tmp_path):
    real = tmp_path / "real" / f"{SID}.jsonl"
    real.parent.mkdir()
    real.write_text("{}\n")
    link = tmp_path / "links" / real.name
    link.parent.mkdir()
    link.symlink_to(real)
    with pytest.raises(NoSession, match="link"):
        find_transcript(str(link), ())


OLD_ID = "0ld00000-0000-4000-8000-0000000000aa"


def _continued_session(cfg, cwd, new_id, old_id):
    """A continued session: the file is named for the new id, and its first records are history copied in under the old one."""
    w = SessionWriter(cfg, str(cwd), new_id)
    w.human("carry on")
    path = w.finish()
    copied = [json.dumps({"type": "user", "cwd": str(cwd), "sessionId": old_id,
                          "timestamp": "2026-12-02T08:00:00.000Z", "message": {"role": "user", "content": "earlier"}})]
    path.write_text("\n".join(copied) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def test_candidate_id_is_the_file_stem_not_the_first_session_id_in_the_records(tmp_path):
    cfg, repo = tmp_path / "cfg", tmp_path / "repo"
    repo.mkdir()
    path = _continued_session(cfg, repo, SID, OLD_ID)
    got = list_candidates(cfg, repo)
    assert [c.session_id for c in got] == [SID]
    assert got[0].continues == (OLD_ID,)
    assert find_session(cfg, got[0].session_id) == path


def test_candidate_with_a_stem_that_is_not_a_session_id_is_not_listed(tmp_path):
    cfg, repo = tmp_path / "cfg", tmp_path / "repo"
    repo.mkdir()
    path = _continued_session(cfg, repo, SID, OLD_ID)
    path.rename(path.with_name("short.jsonl"))
    assert list_candidates(cfg, repo) == []


def test_list_shows_the_stem_id_and_what_it_continues(tmp_path, capsys):
    from session_verdict.cli import main

    cfg, repo = tmp_path / "cfg", tmp_path / "repo"
    repo.mkdir()
    _continued_session(cfg, repo, SID, OLD_ID)
    assert main(["list", "--repo", str(repo), "--config-dir", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert f"{SID}  " in out and f"(continues {OLD_ID})" in out
    assert not any(line.startswith(OLD_ID) for line in out.splitlines())


def test_session_from_a_worktree_is_listed_from_the_main_repo(tmp_path):
    from gitfix import make_repo, run

    cfg, repo, tree = tmp_path / "cfg", tmp_path / "repo", tmp_path / "wt"
    make_repo(repo, {"app.py": "x = 1\n"}, when="2026-12-01T09:00:00Z")
    run(repo, "worktree", "add", "-b", "side", str(tree))
    w = SessionWriter(cfg, str(tree), SID)
    w.human("work in the worktree")
    w.finish()
    other = SessionWriter(cfg, str(tmp_path / "elsewhere"), "bb000000-0000-4000-8000-000000000003")
    other.human("not this repo")
    other.finish()
    assert [c.session_id for c in list_candidates(cfg, repo)] == [SID]
    assert [c.session_id for c in list_candidates(cfg, tree)] == [SID]


def test_none_found_message_names_worktrees_and_the_30_day_cleanup(tmp_path, capsys):
    from session_verdict.cli import main

    repo = tmp_path / "repo"
    repo.mkdir()
    assert main(["list", "--repo", str(repo), "--config-dir", str(tmp_path / "cfg")]) == 0
    out = capsys.readouterr().out
    assert "No sessions found" in out
    assert "--repo <worktree path>" in out and "transcript file path" in out
    assert "30 days" in out and "cleanupPeriodDays" in out
