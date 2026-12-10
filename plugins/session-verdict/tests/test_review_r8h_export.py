"""Review R8h: the exported record's cap is a hard bound; sections_cut names only what was cut."""
import json

from test_review_r8f import synthetic

from session_verdict import export


def with_gaps(monkeypatch, events, gaps):
    """A synthetic record with the given number of events and gaps."""
    size = synthetic(monkeypatch, events)
    record = export._record(None, None, None)
    record["gaps"] = [{"code": f"g{i}", "text": "z" * 200, "affects": [], "next_step": "", "subject": None}
                      for i in range(gaps)]
    monkeypatch.setattr(export, "_record", lambda *a: json.loads(json.dumps(record)))
    return len(export._dump(record).encode()), size


def test_sections_cut_names_events_only_when_an_event_was_cut(monkeypatch):
    with_gaps(monkeypatch, 3, 0)
    record = export._record(None, None, None)
    claim = {"id": 1, "text": "c" * 5000}
    record["claims"]["final"] = [claim] * 4
    monkeypatch.setattr(export, "_record", lambda *a: json.loads(json.dumps(record)))
    full = len(export._dump(record).encode())
    text, kept, total = export.bounded_record(None, None, None, full - 15000)
    cut = json.loads(text)["truncated"]
    assert kept == total == 3 and cut["sections_cut"] == [] and cut["sections_dropped"] == {"claims": 5, "judgements": 1}


def test_a_huge_gaps_section_is_cut_to_the_cap_and_counted(monkeypatch):
    full, _ = with_gaps(monkeypatch, 50, 3000)
    cap = 20_000
    assert full > 10 * cap
    text, kept, total = export.bounded_record(None, None, None, cap)
    record = json.loads(text)
    cut = record["truncated"]
    assert len(text.encode()) <= cap and "gaps" in cut["sections_cut"]
    assert 0 < len(record["gaps"]) < 3000 and cut["gaps_kept"] == len(record["gaps"])
    assert cut["gaps_dropped"] == 3000 - len(record["gaps"]) and kept is not None and total == 50
    assert record["gaps"][0]["code"] == "g0"


def test_a_cap_too_small_for_the_empty_sections_writes_the_verdict_and_the_mark_only(monkeypatch):
    with_gaps(monkeypatch, 50, 300)
    shapes = {}
    for cap in range(150, 800, 25):
        text, kept, _total = export.bounded_record(None, None, None, cap)
        shapes[cap] = (set(json.loads(text)), len(text.encode()) <= cap, kept)
    minimal = [cap for cap, (keys, fits, _) in shapes.items() if keys == {"record_schema", "verdict", "truncated"} and fits]
    assert minimal and all(shapes[cap][2] == 0 for cap in minimal)
    text, _, _ = export.bounded_record(None, None, None, minimal[0])
    record = json.loads(text)
    assert record["verdict"] == "done" and record["truncated"]["gaps_dropped"] == 300
    assert "events" in record["truncated"]["sections_cut"]
