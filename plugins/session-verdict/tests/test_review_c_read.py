"""Review group C items 8 and 11: regular files only, size caps, line and record caps."""
import hashlib
import os
import tracemalloc

import pytest
from builders import SessionWriter
from review_c import (
    SID,
    finishes,
    gap_codes,
)

from session_verdict import records
from session_verdict.lineage import build_timeline
from session_verdict.locate import LocateError, find_session, read_meta
from session_verdict.records import read_jsonl


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return home



# item 8: regular files only, inside the session folder, under a size cap

@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_a_fifo_is_refused_not_read(tmp_path):
    fifo = tmp_path / "s.jsonl"
    os.mkfifo(fifo)
    read = finishes(lambda: read_jsonl(fifo, root=tmp_path))
    assert read.records == [] and read.refused and "regular file" in read.refused


def test_a_symlink_out_of_the_folder_is_refused_and_one_inside_is_followed(tmp_path):
    folder = tmp_path / "session"
    folder.mkdir()
    outside = tmp_path / "outside.jsonl"
    outside.write_text('{"a": 1}\n')
    inside = folder / "real.jsonl"
    inside.write_text('{"b": 2}\n')
    os.symlink(outside, folder / "out.jsonl")
    os.symlink(inside, folder / "in.jsonl")
    refused = read_jsonl(folder / "out.jsonl", root=folder)
    assert refused.records == [] and refused.refused and "outside" in refused.refused
    followed = read_jsonl(folder / "in.jsonl", root=folder)
    assert [r.data for r in followed.records] == [{"b": 2}] and followed.refused is None


def test_a_file_over_the_size_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(records, "MAX_FILE_BYTES", 100)
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n' * 20)
    read = read_jsonl(p)
    assert read.records == [] and read.refused and "100" in read.refused


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_meta_that_is_a_fifo_or_a_link_out_is_none(tmp_path, monkeypatch):
    sub = tmp_path / "agent-abc.jsonl"
    sub.write_text("")
    meta = tmp_path / "agent-abc.meta.json"
    os.mkfifo(meta)
    assert finishes(lambda: read_meta(sub)) is None
    meta.unlink()
    outside = tmp_path.parent / f"{tmp_path.name}-out.json"
    outside.write_text('{"finished": true}')
    os.symlink(outside, meta)
    assert read_meta(sub, tmp_path) is None
    meta.unlink()
    meta.write_text('{"finished": true}')
    assert read_meta(sub) == {"finished": True}
    monkeypatch.setattr(records, "MAX_META_BYTES", 5)
    assert read_meta(sub) is None


def test_a_main_transcript_linked_out_of_its_folder_is_not_found(tmp_path):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("hi")
    real = w.finish()
    moved = tmp_path / "elsewhere.jsonl"
    real.rename(moved)
    os.symlink(moved, real)
    with pytest.raises(LocateError, match="outside"):
        find_session(tmp_path / "config", SID)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_a_subagent_file_that_is_a_fifo_or_linked_out_is_a_gap(tmp_path):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("run the tests in a subagent")
    sub = w.spawn_subagent("tests", "run the tests", agent_id="a1b2c3d4e5f60718")
    sub.say("done")
    sub.finish()
    w.say("Done.")
    main_file = w.finish()
    agent = sub.path
    data = agent.read_bytes()
    agent.unlink()
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(data)
    os.symlink(outside, agent)
    timeline = finishes(lambda: build_timeline(main_file, {}))
    assert "file_refused" in gap_codes(timeline)
    agent.unlink()
    os.mkfifo(agent)
    timeline = finishes(lambda: build_timeline(main_file, {}))
    assert "file_refused" in gap_codes(timeline)


# item 11: line and record caps

def test_a_line_over_the_cap_is_skipped_and_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 1000)
    p = tmp_path / "s.jsonl"
    big = b'{"x": "' + b"y" * 5000 + b'"}\n'
    raw = b'{"a": 1}\n' + big + b'{"c": 3}\n'
    p.write_bytes(raw)
    read = read_jsonl(p)
    assert [(r.line, r.data) for r in read.records] == [(1, {"a": 1}), (3, {"c": 3})]
    assert read.oversize_lines == [2] and read.sha256 == hashlib.sha256(raw).hexdigest()


def test_a_line_of_exactly_the_cap_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 20)
    p = tmp_path / "s.jsonl"
    line = b'{"x": "' + b"y" * 11 + b'"}'
    assert len(line) == 20
    p.write_bytes(line + b"\n" + line)
    read = read_jsonl(p)
    assert len(read.records) == 2 and read.oversize_lines == []


def test_an_oversize_unterminated_last_line_is_counted_not_held(tmp_path, monkeypatch):
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 10)
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n{"b": "' + b"z" * 50)
    read = read_jsonl(p)
    assert read.oversize_lines == [2] and not read.held_last_line


def test_the_record_cap_stops_reading_and_says_where(tmp_path, monkeypatch):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b"".join(b'{"n": %d}\n' % n for n in range(10)))
    read = read_jsonl(p, max_records=3)
    assert [r.data["n"] for r in read.records] == [0, 1, 2] and read.stopped_at == 4


def test_a_long_line_is_not_held_in_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 1 << 20)
    p = tmp_path / "s.jsonl"
    with open(p, "wb") as f:
        f.write(b'{"a": 1}\n{"x": "')
        f.writelines(b"y" * (1 << 20) for _ in range(20))
        f.write(b'"}\n{"c": 3}\n')
    tracemalloc.start()
    read = read_jsonl(p)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert read.oversize_lines == [2] and len(read.records) == 2
    assert peak < 8 << 20, peak


def test_oversize_lines_and_the_record_cap_become_gaps(tmp_path, monkeypatch):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("one")
    w.say("two")
    w.say("three")
    path = w.finish()
    with open(path, "ab") as f:
        f.write(b'{"x": "' + b"y" * 3000 + b'"}\n')
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 2000)
    timeline = build_timeline(path, {})
    assert "oversize_lines" in gap_codes(timeline)
    monkeypatch.setattr(records, "MAX_RECORDS", 2)
    timeline = build_timeline(path, {})
    assert "record_cap" in gap_codes(timeline) and len(timeline.events) <= 2


def test_the_record_cap_is_shared_by_the_session_and_its_subagents(tmp_path, monkeypatch):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("go")
    sub = w.spawn_subagent("tests", "run the tests", agent_id="a1b2c3d4e5f60718")
    sub.say("one")
    sub.say("two")
    sub.say("three")
    sub.finish()
    w.say("Done.")
    path = w.finish()
    main_records = len(read_jsonl(path).records)
    monkeypatch.setattr(records, "MAX_RECORDS", main_records + 1)
    timeline = build_timeline(path, {})
    sub_gaps = [g for g in timeline.gaps if g.code == "record_cap"]
    assert sub_gaps and "agent-a1b2c3d4e5f60718" in sub_gaps[0].text


