"""Tests for linking subagents and child sessions to their spawns and merging one numbered timeline."""

import hashlib
import json
import pathlib

from builders import SessionWriter, completed_line, launched_line

from session_verdict import lineage
from session_verdict.lineage import build_timeline
from session_verdict.model import Actor, Kind

SID = "0a1b2c3d-0000-4000-8000-00000000005a"
CHILD_SID = "0a1b2c3d-0000-4000-8000-00000000005c"
CWD = "/work/repo"


def session(tmp_path, sid=SID):
    """A new session under tmp_path."""
    return SessionWriter(tmp_path / "config", CWD, sid)


def codes(t):
    """The gap codes of a timeline, in order."""
    return [g.code for g in t.gaps]


def set_meta(sub, **fields):
    """Rewrite a written subagent's meta file with fields changed."""
    meta = sub.path.with_name(f"agent-{sub.agent_id}.meta.json")
    data = json.loads(meta.read_text(encoding="utf-8"))
    data.update(fields)
    meta.write_text(json.dumps(data), encoding="utf-8")


def rewrite(path, change):
    """Apply change(record) -> record to every line of a written transcript."""
    lines = [json.dumps(change(json.loads(line))) + "\n"
             for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines()]
    pathlib.Path(path).write_text("".join(lines), encoding="utf-8")


def test_subagent_linked_by_tool_use_id(tmp_path):
    w = session(tmp_path)
    w.human("run the tests in a subagent")
    sub = w.spawn_subagent("tests", "run the tests", agent_id="a1b2c3d4e5f60718")
    sub.bash("pytest -q", "3 passed")
    sub.say("All 3 tests pass.")
    sub.finish()
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    info = t.agents["a1b2c3d4e5f60718"]
    assert info.linked and info.parent_agent_id == "main"
    assert info.actor is Actor.SUBAGENT and info.finished and info.description == "tests"
    assert info.file == f"{SID}/subagents/agent-a1b2c3d4e5f60718.jsonl"
    spawn = next(e for e in t.events if e.kind is Kind.SPAWN)
    assert info.spawn_seq == spawn.seq and spawn.tool_use_id == sub.tool_use_id
    shell = next(e for e in t.events if e.kind is Kind.SHELL)
    assert shell.agent_id == "a1b2c3d4e5f60718" and shell.parent_agent_id == "main" and shell.actor is Actor.SUBAGENT
    assert t.agents["main"].actor is Actor.MAIN and t.agents["main"].parent_agent_id is None
    assert t.gaps == []


def test_subagent_file_removed_gives_record_missing_gap(tmp_path):
    w = session(tmp_path)
    w.human("run the tests in a subagent")
    sub = w.spawn_subagent("tests", "run the tests")
    sub.say("All 3 tests pass.")
    sub.finish()
    w.say("Done.")
    path = w.finish()
    sub.path.unlink()
    sub.path.with_name(f"agent-{sub.agent_id}.meta.json").unlink()
    t = build_timeline(path, {})
    assert [g.code for g in t.gaps] == ["subagent_record_missing"]
    assert t.gaps[0].text == f"Subagent {sub.agent_id[:4]} (tests): spawn call found, transcript file not found."
    assert t.gaps[0].affects == () and t.gaps[0].next_step is None
    assert sub.agent_id not in t.agents


def test_unread_subagent_gaps_name_the_agent_as_subject(tmp_path):
    w = session(tmp_path)
    w.human("go")
    gone = w.spawn_subagent("tests", "run the tests")
    gone_path = gone.finish()
    orphan = w.orphan_subagent("nested", "do the nested part", agent_id="a9")
    orphan.finish()
    w.say("Done.")
    main = w.finish()
    gone_path.unlink()
    t = build_timeline(main, {})
    assert {(g.code, g.subject) for g in t.gaps} >= {("subagent_record_missing", f"agent:{gone.agent_id}"),
                                                     ("unlinked_subagent", "agent:a9")}


def test_meta_toolUseId_matching_no_spawn_is_unlinked(tmp_path):  # ac04 safe path
    w = session(tmp_path)
    w.human("go")
    orphan = w.orphan_subagent("nested", "do the nested part", agent_id="a9")
    orphan.bash("pytest -q", "3 passed")
    orphan.finish()
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    assert not t.agents["a9"].linked and "unlinked_subagent" in [g.code for g in t.gaps]
    assert t.agents["a9"].parent_agent_id is None and t.agents["a9"].spawn_seq is None
    kept = [e for e in t.events if e.agent_id == "a9"]
    assert kept and all(e.parent_agent_id is None for e in kept)


def test_spawn_result_naming_another_agent_does_not_link(tmp_path):
    w = session(tmp_path)
    w.human("go")
    sub = w.spawn_subagent("tests", "run the tests")
    sub.finish()
    path = w.finish()
    rewrite(path, lambda r: {**r, "toolUseResult": {**r["toolUseResult"], "agentId": "aother"}}
            if isinstance(r.get("toolUseResult"), dict) and r["toolUseResult"].get("agentId") == sub.agent_id else r)
    t = build_timeline(path, {})
    assert not t.agents[sub.agent_id].linked
    assert codes(t) == ["unlinked_subagent", "subagent_record_missing"]


def test_nested_chain_links_whatever_the_file_order(tmp_path):
    w = session(tmp_path)
    w.human("go")
    # ids sort against the chain order, so linking needs more than one pass
    a = w.spawn_subagent("outer", "split it", agent_id="azz")
    b = a.spawn_subagent("middle", "split again", agent_id="amm", result_names_id=True)
    c = b.spawn_subagent("inner", "run the tests", background=True, agent_id="aaa")
    c.bash("pytest -q", "3 passed")
    c.finish()
    b.finish()
    a.finish()
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    assert [(k, t.agents[k].linked, t.agents[k].parent_agent_id) for k in ("azz", "amm", "aaa")] == [
        ("azz", True, "main"), ("amm", True, "azz"), ("aaa", True, "amm")]
    assert t.gaps == []


def test_report_quoting_its_childs_id_does_not_break_the_chain(tmp_path):
    w = session(tmp_path)
    w.human("go")
    a = w.spawn_subagent("outer", "split it", agent_id="azz")
    b = a.spawn_subagent("middle", "split again", agent_id="amm", result_names_id=True)
    c = b.spawn_subagent("inner", "run the tests", background=True, agent_id="aaa")
    c.finish()
    b.say(f"Started inner. agentId: aaa\n{launched_line('aaa')}")
    b.finish()
    a.finish()
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    assert [(k, t.agents[k].linked, t.agents[k].parent_agent_id) for k in ("azz", "amm", "aaa")] == [
        ("azz", True, "main"), ("amm", True, "azz"), ("aaa", True, "amm")]
    assert t.gaps == []


def test_linking_cycle_outside_main_stays_unlinked(tmp_path):
    w = session(tmp_path)
    w.human("go")
    a = w.orphan_subagent("first", "do it", agent_id="acyc1")
    b = a.spawn_subagent("second", "do it", background=True, agent_id="acyc2")
    back = b.tool("Agent", {"description": "first", "prompt": "do it", "subagent_type": "general-purpose"},
                  f"Async agent launched successfully.\n{launched_line('acyc1')}")
    a.finish()
    b.finish()
    path = w.finish()
    set_meta(a, toolUseId=back)
    t = build_timeline(path, {})
    assert not t.agents["acyc1"].linked and not t.agents["acyc2"].linked
    assert codes(t).count("unlinked_subagent") == 2


def test_fork_spawn_inside_own_file_does_not_self_link(tmp_path):  # design §6 fork note
    w = session(tmp_path)
    w.human("go")
    fork = w.spawn_subagent("forked", "carry on", agent_id="afork", fork=True)
    fork.say("Forked work done.")
    fork.finish()
    path = w.finish()
    # make the fork's own copy of the spawn name the fork itself, so only the holder rule keeps it from linking
    rewrite(fork.path, lambda r: {**r, "message": {**r["message"], "content": [
        {**b, "content": [{"type": "text", "text": "Fork started - that fork is you.\n" + completed_line("afork")}]}
        for b in r["message"]["content"]]}} if r.get("type") == "user" else r)
    t = build_timeline(path, {})
    assert t.agents["afork"].linked and t.agents["afork"].parent_agent_id == "main"
    assert t.gaps == []
    # with the parent's spawn gone, the copy in its own file links nothing
    rewrite(path, lambda r: {**r, "message": {**r["message"], "content": [
        {**b, "id": "toolu_gone"} if b.get("type") == "tool_use" else
        {**b, "tool_use_id": "toolu_gone"} if b.get("type") == "tool_result" else b
        for b in r["message"]["content"]]}} if isinstance((r.get("message") or {}).get("content"), list) else r)
    t = build_timeline(path, {})
    assert not t.agents["afork"].linked and t.agents["afork"].parent_agent_id is None
    assert "unlinked_subagent" in codes(t)


def test_unfinished_subagent_gap(tmp_path):
    w = session(tmp_path)
    w.human("go")
    sub = w.spawn_subagent("long job", "run everything", background=True)
    sub.bash("pytest -q", "3 passed")
    w.say("Waiting.")
    t = build_timeline(w.finish(), {})
    assert t.agents[sub.agent_id].linked and not t.agents[sub.agent_id].finished
    assert codes(t) == ["unfinished_subagent"]
    assert sub.agent_id in t.gaps[0].text


def test_missing_meta_is_unlinked_and_unfinished(tmp_path):
    w = session(tmp_path)
    w.human("go")
    sub = w.spawn_subagent("tests", "run the tests")
    sub.finish()
    path = w.finish()
    sub.path.with_name(f"agent-{sub.agent_id}.meta.json").unlink()
    t = build_timeline(path, {})
    info = t.agents[sub.agent_id]
    assert not info.linked and not info.finished
    assert codes(t) == ["unlinked_subagent", "unfinished_subagent"]


def test_child_unreachable_and_with_export(tmp_path):
    w = session(tmp_path)
    w.human("start a child")
    w.child_session("run the suite remotely", "session_01childAAAA")
    w.child_report("session_01childAAAA", "All 12 tests pass.")
    w.say("The child reports all 12 tests pass.")
    path = w.finish()
    t = build_timeline(path, {})
    assert codes(t) == ["child_unreachable"]
    gap = t.gaps[0]
    assert gap.text == 'Child session 01ch...: asked "run the suite remotely", reported "All 12 tests pass.", 0 messages sent, 1 report received.'
    assert gap.next_step == "export its transcript and pass `--child session_01childAAAA=<file>`"
    assert gap.affects == ()
    assert not any(k.startswith("child:") for k in t.agents)

    child = SessionWriter(tmp_path / "export", "/remote/repo", CHILD_SID)
    child.human("run the suite remotely")
    child.bash("pytest -q", "12 passed")
    child.say("All 12 tests pass.")
    export = child.finish()
    t = build_timeline(path, {"session_01childAAAA": export})
    assert codes(t) == []
    info = t.agents["child:session_01childAAAA"]
    assert info.linked and info.actor is Actor.CHILD and info.parent_agent_id == "main"
    assert info.file == "child:session_01childAAAA"
    spawn = next(e for e in t.events if e.kind is Kind.CHILD_SPAWN)
    assert info.spawn_seq == spawn.seq
    shell = next(e for e in t.events if e.kind is Kind.SHELL)
    assert shell.actor is Actor.CHILD and shell.agent_id == "child:session_01childAAAA"
    assert shell.source.file == "child:session_01childAAAA" and shell.parent_agent_id == "main"
    assert t.transcript_hashes["child:session_01childAAAA"] == hashlib.sha256(export.read_bytes()).hexdigest()


def test_child_unreachable_without_a_report(tmp_path):
    w = session(tmp_path)
    w.human("start a child")
    w.child_session("lint it remotely", "session_01childBBBB")
    w.say("Started.")
    t = build_timeline(w.finish(), {})
    assert codes(t) == ["child_unreachable"]
    assert t.gaps[0].text == 'Child session 01ch...: asked "lint it remotely", reported nothing, 0 messages sent, 0 reports received.'
    assert "session_01childBBBB" in t.gaps[0].next_step


def test_failed_child_start_is_not_unreachable(tmp_path):
    w = session(tmp_path)
    w.human("start a child")
    w.tool("mcp__claude-code-remote__create_session", {"title": "t", "prompt": "run it"}, "quota exceeded",
           is_error=True)
    w.say("Could not start it.")
    t = build_timeline(w.finish(), {})
    assert t.gaps == []


def test_resume_parent_outside_file_is_possible_earlier_session(tmp_path):  # ac10 safe path
    w = session(tmp_path)
    w.resumed_from("0a1b2c3d-1111-4000-8000-0000000000ff")
    w.human("carry on")
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    assert codes(t) == ["possible_earlier_session"]


def test_first_event_not_human_starts_mid_session(tmp_path):
    w = session(tmp_path)
    w.say("Picking up where it left off.")
    w.human("go on")
    t = build_timeline(w.finish(), {})
    assert codes(t) == ["starts_mid_session"]


def test_compaction_spares_starts_mid_session(tmp_path):
    w = session(tmp_path)
    w.human("the original ask")
    w.say("Working.")
    w.compact("The user asked for the original ask.")
    w.say("Done.")
    path = w.finish()
    text = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(text[2:]) + "\n", encoding="utf-8")  # the early lines are gone
    t = build_timeline(path, {})
    assert "starts_mid_session" not in codes(t)


def test_merge_order_is_stable(tmp_path):
    w = session(tmp_path)
    w.human("go")
    sub = w.spawn_subagent("tests", "run the tests", background=True)
    w.bash("ruff check .", "All checks passed!")
    sub.bash("pytest -q", "3 passed")
    sub.say("All 3 tests pass.")
    sub.finish()
    w.child_session("run remotely", "session_01childCCCC")
    w.say("Done.")
    path = w.finish()
    child = SessionWriter(tmp_path / "export", "/remote/repo", CHILD_SID)
    child.human("run remotely")
    child.bash("pytest -q", "1 passed")
    export = child.finish()
    t = build_timeline(path, {"session_01childCCCC": export})
    assert [e.seq for e in t.events] == list(range(len(t.events)))
    keys = [(e.timestamp, e.source.file, e.source.line) for e in t.events]
    assert keys == sorted(keys)
    assert {e.actor for e in t.events} == {Actor.MAIN, Actor.SUBAGENT, Actor.CHILD}
    again = build_timeline(path, {"session_01childCCCC": export})
    assert again.events == t.events and again.agents == t.agents and again.gaps == t.gaps


def test_timeline_fields(tmp_path):
    w = session(tmp_path)
    w.human("go\u200b")
    sub = w.spawn_subagent("tests", "run the tests")
    sub.bash("echo hi", "hi\u200b")
    sub.say("ok")
    sub.finish()
    path = w.finish()
    t = build_timeline(path, {})
    assert t.session_id == SID and t.cwd == CWD and t.version == "2.1.337"
    assert t.first_timestamp == "2026-12-02T09:00:00.000Z"
    assert t.invisible_removed == 2
    assert t.transcript_hashes == {
        f"{SID}.jsonl": hashlib.sha256(path.read_bytes()).hexdigest(),
        f"{SID}/subagents/agent-{sub.agent_id}.jsonl": hashlib.sha256(sub.path.read_bytes()).hexdigest()}


def test_child_export_no_spawn_names_is_unlinked(tmp_path):
    w = session(tmp_path)
    w.human("go")
    w.say("Done.")
    path = w.finish()
    child = SessionWriter(tmp_path / "export", "/remote/repo", CHILD_SID)
    child.human("run remotely")
    child.bash("pytest -q", "1 passed")
    t = build_timeline(path, {"session_01childDDDD": child.finish()})
    info = t.agents["child:session_01childDDDD"]
    assert not info.linked and info.parent_agent_id is None and info.spawn_seq is None
    assert any(e.agent_id == "child:session_01childDDDD" for e in t.events)
    assert codes(t) == ["unlinked_subagent"]
    assert "session_01childDDDD" in t.gaps[0].text
    assert t.gaps[0].affects == () and t.gaps[0].next_step is None


def test_unknown_record_types_one_gap_per_file(tmp_path):
    w = session(tmp_path)
    w.human("go")
    w.raw({"type": "zz-invented", "timestamp": "2026-12-02T09:00:05.000Z"})
    w.raw({"type": "aa-invented", "timestamp": "2026-12-02T09:00:06.000Z"})
    w.raw({"type": "zz-invented", "timestamp": "2026-12-02T09:00:07.000Z"})
    sub = w.spawn_subagent("tests", "run the tests")
    sub.raw({"type": "aa-invented", "timestamp": "2026-12-02T09:00:08.000Z"})
    sub.finish()
    t = build_timeline(w.finish(), {})
    gaps = [g for g in t.gaps if g.code == "unknown_record_types"]
    assert len(gaps) == 2 and codes(t) == ["unknown_record_types", "unknown_record_types"]
    assert f"{SID}.jsonl" in gaps[0].text and "aa-invented (1), zz-invented (2)" in gaps[0].text
    assert f"agent-{sub.agent_id}.jsonl" in gaps[1].text and "aa-invented (1)" in gaps[1].text
    assert all(g.affects == () and g.next_step is None for g in gaps)


def test_held_last_line_gap(tmp_path):
    w = session(tmp_path)
    w.human("go")
    w.say("Done.")
    t = build_timeline(w.finish(half_written_tail='{"type": "assistant", "mess'), {})
    assert codes(t) == ["held_last_line"]
    assert f"{SID}.jsonl" in t.gaps[0].text
    assert t.gaps[0].affects == () and t.gaps[0].next_step is None


def test_unreadable_lines_gap(tmp_path):
    w = session(tmp_path)
    w.human("go")
    w.say("Done.")
    path = w.finish()
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[0], "not json", "[1, 2]", lines[1]]) + "\n", encoding="utf-8")
    t = build_timeline(path, {})
    assert codes(t) == ["unreadable_lines"]
    assert f"{SID}.jsonl" in t.gaps[0].text and "2 " in t.gaps[0].text
    assert t.gaps[0].affects == () and t.gaps[0].next_step is None


def test_cross_session_preamble_entry_is_cut_from_a_child_report():
    data_file = pathlib.Path(lineage.__file__).with_name("data") / "cross_session.json"
    data = json.loads(data_file.read_text(encoding="utf-8"))
    assert lineage._body(f"{data['preamble']}\n\n    All 12\n    tests pass.") == "All 12 tests pass."
    assert lineage._body("Deployed; the dry-run works.") == "Deployed; the dry-run works."
    assert lineage._body(f"Quoted: {data['preamble']}") == f"Quoted: {data['preamble']}"


def test_untrusted_description_and_child_id_are_neutralised(tmp_path):
    w = session(tmp_path)
    w.human("go")
    sub = w.spawn_subagent("te`sts\nnow", "run the tests")
    sub.finish()
    w.child_session("run `it`", "bad`id\nx")
    w.say("Done.")
    path = w.finish()
    sub.path.unlink()
    sub.path.with_name(f"agent-{sub.agent_id}.meta.json").unlink()
    t = build_timeline(path, {})
    missing = next(g for g in t.gaps if g.code == "subagent_record_missing")
    assert missing.text == f"Subagent {sub.agent_id[:4]} (te'sts\\x0anow): spawn call found, transcript file not found."
    child = next(g for g in t.gaps if g.code == "child_unreachable")
    assert "`" not in child.text and "\n" not in child.text and "'it'" in child.text
    assert child.next_step == "export its transcript and pass `--child <id>=<file>`"
    assert child.subject == "child:bad`id\nx"
