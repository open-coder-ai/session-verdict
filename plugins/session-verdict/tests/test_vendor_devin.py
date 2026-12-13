"""SV-R1d: the Devin Local export reader (vendors/devin_local.py) reads only the main chain and maps each call to an event."""
from __future__ import annotations

import copy
import gzip
import json
from collections import Counter
from pathlib import Path

from session_verdict.model import Actor, Kind, Status
from session_verdict.vendors import devin_local as devin

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "devin" / "devin-session.json"
IDS = {"session_id": "s", "agent_id": "main", "parent_agent_id": None, "actor": Actor.MAIN, "source_name": "devin.json"}


def _load() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _role(node: dict) -> str:
    return json.loads(node["chat_message"])["role"]


def _content(node: dict) -> str:
    return json.loads(node["chat_message"])["content"]


def test_only_the_main_chain_is_read_and_a_repeated_branch_prompt_is_not_counted_twice():
    doc = _load()
    chain, gaps = devin.main_chain(doc)
    chain_ids = {node["node_id"] for node in chain}
    off = [node for node in doc["message_nodes"] if node["node_id"] not in chain_ids]
    assert len(chain) == 60 and len(doc["message_nodes"]) == 64 and len(off) == 4
    assert [g.code for g in gaps] == []
    branch_prompts = [_content(node) for node in off if _role(node) == "user"]
    chain_prompts = [_content(node) for node in chain if _role(node) == "user"]
    assert len(branch_prompts) == 1 and branch_prompts[0] in chain_prompts
    assert len(chain_prompts) == 4
    events = devin.read(FIXTURE, **IDS).events
    assert {event.source.line for event in events} <= {node["row_id"] for node in chain}


def test_counts_per_kind_match_the_fixture():
    counts = Counter(event.kind for event in devin.read(FIXTURE, **IDS).events)
    assert counts == Counter({Kind.WEB: 16, Kind.READ: 8, Kind.EDIT: 2, Kind.TOOL: 5})
    assert sum(counts.values()) == 31  # one event per tool result on the main chain


def test_the_failed_call_is_failed_and_the_rest_completed():
    events = devin.read(FIXTURE, **IDS).events
    failed = [(e.tool_use_id, e.name, e.kind) for e in events if e.status is Status.FAILED]
    assert failed == [("call_29", "write", Kind.EDIT)]
    assert Counter(e.status for e in events) == Counter({Status.COMPLETED: 30, Status.FAILED: 1})


def test_an_unknown_kind_is_kept_and_counted():
    result = devin.read(FIXTURE, **IDS)
    tools = [event for event in result.events if event.kind is Kind.TOOL]
    assert len(tools) == 5 and {event.name for event in tools} == {"todo_write"}
    assert result.unknown_types == {"todo_write": 5}


def test_a_node_whose_parent_is_missing_is_reported_and_the_walk_stops_there():
    doc = _load()
    chain_ids = [node["node_id"] for node in devin.main_chain(doc)[0]]
    gone = chain_ids[10]
    doc["message_nodes"] = [node for node in doc["message_nodes"] if node["node_id"] != gone]
    chain, gaps = devin.main_chain(doc)
    assert [node["node_id"] for node in chain] == chain_ids[11:]
    assert devin.BROKEN in [g.code for g in gaps]  # the child of the removed node is also an orphan, reported too
    result = devin.events_of(doc, **IDS)
    assert devin.BROKEN in [g.code for g in result.gaps]
    assert len(result.events) == 31 - sum(1 for node in devin.main_chain(_load())[0][:11] if _role(node) == "tool")


def test_an_orphan_node_off_the_chain_is_reported_and_changes_nothing_else():
    doc = _load()
    chain_ids = {node["node_id"] for node in devin.main_chain(doc)[0]}
    for node in doc["message_nodes"]:
        if node["node_id"] not in chain_ids:
            node["parent_node_id"] = 999999
            break
    result = devin.events_of(doc, **IDS)
    assert devin.ORPHANS in [g.code for g in result.gaps]
    assert len(result.events) == 31


def test_a_file_that_is_not_an_export_is_refused_with_one_gap(tmp_path):
    bad = tmp_path / "export.json"
    bad.write_text("[1, 2]", encoding="utf-8")
    result = devin.read(bad, **IDS)
    assert result.events == [] and [g.code for g in result.gaps] == [devin.NOT_READ]


def test_a_gzipped_export_reads_the_same_events_as_the_plain_one(tmp_path):
    packed = tmp_path / "devin-session.json.gz"
    with gzip.open(packed, "wb") as handle:
        handle.write(FIXTURE.read_bytes())
    plain = devin.read(FIXTURE, **IDS)
    zipped = devin.read(packed, **IDS)
    assert [(e.kind, e.tool_use_id, e.status) for e in zipped.events] == [
        (e.kind, e.tool_use_id, e.status) for e in plain.events]


def _execute_call(doc: dict, text: str | None) -> dict:
    """A copy of the fixture whose first tool call is re-cast as a command: the shape no sample has shown."""
    edited = copy.deepcopy(doc)
    first_id = devin.events_of(doc, **IDS).events[0].tool_use_id
    row = next(r for r in edited["tool_call_state"] if r["tool_call_id"] == first_id)
    call = json.loads(row["tool_call_json"])
    call.update({"kind": "execute", "title": "Run command", "rawInput": {"command": "example"},
                 "_meta": {"cognition.ai/inferenceToolName": "exec"}})
    row["tool_call_json"] = json.dumps(call)
    update = {"toolCallId": row["tool_call_id"], "status": "completed"}
    if text is not None:
        update["content"] = [{"type": "content", "content": {"type": "text", "text": text}}]
    row["tool_call_update_json"] = json.dumps(update)
    return edited


def test_a_command_without_a_stated_exit_code_has_an_unknown_exit_never_zero():
    # UNCONFIRMED by any sample: no Devin Local sample has run a command; this only pins the code's own rule
    shell = [e for e in devin.events_of(_execute_call(_load(), None), **IDS).events if e.kind is Kind.SHELL]
    assert len(shell) == 1
    assert shell[0].detail["exit_code"] is None and shell[0].detail["exit_evidence"] == "none"
    assert shell[0].status is Status.COMPLETED


def test_a_command_whose_update_plainly_states_its_exit_code_keeps_that_code():
    shell = [e for e in devin.events_of(_execute_call(_load(), "Exit code 3\nsome output"), **IDS).events
             if e.kind is Kind.SHELL]
    assert len(shell) == 1
    assert shell[0].detail["exit_code"] == 3 and shell[0].detail["exit_evidence"] == "numeric"


def test_a_missing_main_chain_node_reads_nothing_and_says_so():
    doc = _load()
    doc["session"][0]["main_chain_id"] = 999999
    result = devin.events_of(doc, **IDS)
    assert result.events == [] and devin.NO_MAIN in [g.code for g in result.gaps]
