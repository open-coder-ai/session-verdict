"""The exported record and the run-info file."""
import json
from dataclasses import replace
from pathlib import Path

from test_report import EXAMPLES, SECRET, claims, timeline

from session_verdict import __version__
from session_verdict.claims import Claims
from session_verdict.export import record_json, run_info_json
from session_verdict.model import Claim, Gap, Mismatch

SNAP = Path(__file__).parent / "snapshots"
KEYS = {"record_schema", "session_id", "tree", "head", "transcript_hashes", "events", "claims", "judgements", "reruns",
        "commands_from", "gaps", "mismatches", "verdict", "why", "version"}
GAP = Gap("child_unreachable", "Linked session 01KX...: asked \"run the deploy dry-run\".", ("c2",), "export it",
          "child:session_01KXABCD")


def outcome():
    """Example 3 with the gap behind its child line and an earlier claim."""
    o = EXAMPLES[3]
    return replace(o, decision=replace(o.decision, gaps=(GAP,)))


def all_claims(o):
    """The outcome's final claims, one earlier claim and one subagent report."""
    earlier = Claim("e1", "Tests pass now.", "test", "all", None, 1, "main", False)
    report = Claim("r1", "tests pass", "test", "all", None, 2, "b7e2c3d4e5f60718", False)
    return Claims(claims(o).final, [earlier], {"b7e2c3d4e5f60718": [report]}, "")


def test_record_snapshot():
    o = outcome()
    text = record_json(o, timeline(o), all_claims(o))
    number = f'"version": "{__version__}"'
    assert text.count(number) == 1  # the golden file holds no number, so a release does not turn it red
    assert text.replace(number, '"version": ""') == (SNAP / "record1.json").read_text(encoding="utf-8")


def test_record_shape():
    o = outcome()
    text = record_json(o, timeline(o), all_claims(o))
    record = json.loads(text)
    assert set(record) == KEYS and record["record_schema"] == 1
    assert text == json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert record["session_id"] == o.facts.session_id and record["head"] == o.facts.head
    assert record["tree"] == o.facts.tree and record["verdict"] == "Partly done"
    assert [c["id"] for c in record["claims"]["earlier"]] == ["e1"]
    assert list(record["claims"]["reports"]) == ["b7e2c3d4e5f60718"]


def test_record_gaps_keep_their_subject():
    o = outcome()
    record = json.loads(record_json(o, timeline(o), all_claims(o)))
    assert record["gaps"] == [{"code": "child_unreachable", "text": GAP.text, "affects": ["c2"],
                               "next_step": "export it", "subject": "child:session_01KXABCD"}]


def test_record_events_carry_no_clock_time_or_output():
    o = outcome()
    event = json.loads(record_json(o, timeline(o), all_claims(o)))["events"][0]
    assert "timestamp" not in event and "output" not in event["detail"]
    assert event["detail"] == {"command": "python3 -m pytest -q", "exit_code": 0}
    assert event["confidence_of_capture"] == "full" and event["source"] == {"file": f"{o.facts.session_id}.jsonl",
                                                                           "line": 3}


def test_record_redacts_every_string_and_escapes_lone_surrogates():
    o = outcome()
    o = replace(o, mismatches=(Mismatch(f"agent-{SECRET}", f"token {SECRET}", "never ran", 1, False),))
    c = all_claims(o)
    c = Claims(c.final, [replace(c.earlier[0], text="bad \udc80 byte")], {SECRET: c.reports["b7e2c3d4e5f60718"]}, "")
    text = record_json(o, timeline(o), c)
    assert "ghp_" not in text
    assert "bad \\\\x80 byte" in text
    text.encode("utf-8")


def test_run_info_holds_the_clock():
    text = run_info_json({"read": 0.25, "judge": 1.5}, "2026-12-05T10:00:00Z")
    assert json.loads(text) == {"run_info_schema": 1, "started": "2026-12-05T10:00:00Z",
                                "durations": {"judge": 1.5, "read": 0.25}}
    assert text == json.dumps(json.loads(text), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def test_carried_claim_is_labelled_in_the_record():
    o = outcome()
    carried = replace(claims(o).final[0], carried_from="01:20:11 UTC")
    record = json.loads(record_json(o, timeline(o), Claims([carried], [], {}, "")))
    assert record["claims"]["final"][0]["carried_from"] == "01:20:11 UTC"
    assert all("carried_from" not in c for c in json.loads(record_json(o, timeline(o), all_claims(o)))["claims"]["final"])
